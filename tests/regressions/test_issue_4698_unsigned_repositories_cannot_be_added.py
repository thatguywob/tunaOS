"""Issue #4698: the package-source gate must see repositories added in scripts.

PACKAGE-SOURCING.md says an https repository must stay signed, but the gate
read only manifests and tunaos.toml. sailfin (`zypper addrepo -fG`) and the
CachyOS overlay (`SigLevel = Never`) turned signature checks off in places
the gate never looked (issue evidence at 422976d). An addition of any of
these forms must fail, including when its command spans multiple lines.
"""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location(
    "check_package_sources", ROOT / "scripts" / "check-package-sources.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def diff(path, *added):
    body = "".join(f"+{line}\n" for line in added)
    return f"+++ b/{path}\n@@ -0,0 +10,{len(added)} @@\n{body}"


def test_the_sailfin_and_cachyos_shapes_are_rejected():
    cases = [
        ("Containerfile.opensuse", "    retry_zypper --non-interactive addrepo -fG \\"),
        ("Containerfile.opensuse", "    zypper addrepo --no-gpgcheck https://x/ y"),
        ("Containerfile.opensuse", "    zypper --gpg-auto-import-keys refresh && \\"),
        ("build_scripts/overlay/cachyos.sh", "sed -i 's/SigLevel *=.*/SigLevel = Never/' \"$c\""),
        ("build_scripts/overlay/x.sh", "echo 'SigLevel = Optional TrustAll' >> /etc/pacman.conf"),
        ("build_scripts/x.sh", "echo 'RemoteFileSigLevel = PackageNever' >> /etc/pacman.conf"),
        ("build_scripts/x.sh", "echo 'SigLevel = Required PackageTrustAll' >> /etc/pacman.conf"),
        ("build_scripts/x.sh", "echo gpgcheck=0"),
        ("build_scripts/x.sh", "dnf install --nogpgcheck foo"),
        ("build_scripts/x.sh", "rpm -ivh --nosignature a.rpm"),
    ]
    for path, line in cases:
        assert MODULE.unsigned_source_errors(diff(path, line)), (path, line)


def test_signed_repositories_and_other_files_pass():
    assert MODULE.unsigned_source_errors(diff(
        "Containerfile.opensuse", "zypper --non-interactive addrepo -f https://x/ y")) == []
    assert MODULE.unsigned_source_errors(diff("docs/x.md", "use SigLevel = Never")) == []
    assert MODULE.unsigned_source_errors(diff("build_scripts/x.sh", "# never SigLevel = Never")) == []


def test_only_the_listed_file_mount_exception_passes():
    line = 'echo "gpgcheck=0"'
    assert MODULE.unsigned_source_errors(diff("build_scripts/desktop/install-desktop.sh", line)) == []
    assert MODULE.unsigned_source_errors(diff("build_scripts/x.sh", line))
    assert MODULE.unsigned_source_errors(diff(
        "build_scripts/x.sh", line + " # package-source-exempt: digest-pinned file:// mount"))


def test_a_new_switch_on_a_continuation_is_rejected():
    patch = (
        "+++ b/Containerfile.opensuse\n@@ -10,2 +10,3 @@\n"
        " RUN zypper addrepo \\\n"
        "+    -fG \\\n"
        "     https://packages.example/ example\n"
    )
    errors = MODULE.unsigned_source_errors(patch)
    assert errors and errors[0].startswith("Containerfile.opensuse:11:")


def test_an_unchanged_command_in_diff_context_does_not_fail():
    patch = (
        "+++ b/Containerfile.opensuse\n@@ -10,2 +10,3 @@\n"
        " RUN zypper addrepo -fG https://packages.example/ example\n"
        " RUN zypper install -y some-package\n"
        "+RUN test -x /usr/bin/some-package\n"
    )
    assert MODULE.unsigned_source_errors(patch) == []


def test_the_error_names_file_and_line():
    errors = MODULE.unsigned_source_errors(diff("build_scripts/x.sh", "ok", "echo gpgcheck=0"))
    assert errors and errors[0].startswith("build_scripts/x.sh:11:")


@pytest.mark.parametrize(
    ("failure", "steps", "status"),
    [
        ("--recv-keys", "--init --populate --recv-keys", 23),
        ("--lsign-key", "--init --populate --recv-keys --lsign-key", 23),
        ("download", "--init --populate --recv-keys --lsign-key download", 22),
        ("checksum", "--init --populate --recv-keys --lsign-key download", 1),
    ],
)
def test_cachyos_bootstrap_stops_before_install_on_failure(tmp_path, failure, steps, status):
    # Use real checksum verification, but never mutate the host's package DB.
    # If the script attempts to install, stop it before it reaches the repo setup.
    prelude = r"""
pacman-key() {
    echo "$1" >>"$log"
    if [[ "$1" == "$failure" ]]; then return 23; fi
}
mkdir() { :; }
curl() {
    echo download >>"$log"
    if [[ "$failure" == download ]]; then return 22; fi
    local url="${@: -1}"
    echo 'not the pinned bytes' >"${url##*/}"
}
pacman() {
    echo install >>"$log"
    kill -TERM "$script_pid"
    exit 99
}
export -f pacman-key mkdir curl pacman
export log="$1/steps" TMPDIR="$1" failure="$2" script_pid="$$"
exec bash "$3"
"""
    result = subprocess.run(
        ["bash", "-c", prelude, "bootstrap", str(tmp_path), failure,
         str(ROOT / "build_scripts" / "overlay" / "cachyos.sh")],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == status, result.stderr
    assert (tmp_path / "steps").read_text().split() == steps.split()
    assert list(tmp_path.iterdir()) == [tmp_path / "steps"]
