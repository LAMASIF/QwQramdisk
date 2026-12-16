"""Linux host setup helpers.

QwQramdisk bundles the USB, SSH and image tools.  Linux still needs the
standard runtime libraries, the usbmuxd daemon used by iproxy, and a udev
rule that lets the logged-in user open Apple USB devices in DFU mode.
This module checks those pieces and can install the missing parts.
"""
import os
import shutil
import tempfile
from pathlib import Path

from .common import (has_library, host_platform, progress, run,
                     usbmuxd_installed, usbmuxd_socket)

UDEV_PATH = Path("/etc/udev/rules.d/39-qwqramdisk.rules")
UDEV_RULE = (b'# Apple iPhone/iPad/iPod USB access for QwQramdisk\n'
             b'SUBSYSTEM=="usb", ATTR{idVendor}=="05ac", '
             b'MODE:="0666", TAG+="uaccess"\n')
RULE_DIRS = (Path("/etc/udev/rules.d"), Path("/run/udev/rules.d"),
             Path("/usr/lib/udev/rules.d"))
USBMUXD_DROPIN = Path(
    "/etc/systemd/system/usbmuxd.service.d/no-preflight.conf")
USBMUXD_DROPIN_TEXT = """[Service]
ExecStart=
ExecStart=/usr/sbin/usbmuxd --systemd --no-preflight
"""


def _apple_rule_present():
    for root in RULE_DIRS:
        if not root.is_dir():
            continue
        for path in root.glob("*.rules"):
            try:
                text = path.read_text(errors="replace")
            except OSError:
                continue
            if "05ac" in text and ("uaccess" in text or "0666" in text):
                return True
    return False


def _usbmuxd_args():
    """Return the running usbmuxd command line, if any."""
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = [part.decode(errors="replace") for part in raw.split(b"\0")
                if part]
        if args and Path(args[0]).name == "usbmuxd":
            return args
    return None


def usbmuxd_preflight_configured():
    """Whether usbmuxd runs without the lockdownd preflight.

    SSH ramdisks do not run lockdownd, so stock usbmuxd hides them from
    iproxy after preflight fails.  ``--no-preflight`` makes the restore
    device visible and is required for boot/mount/activation on Linux.
    """
    if USBMUXD_DROPIN.is_file():
        try:
            text = USBMUXD_DROPIN.read_text(errors="replace")
        except OSError:
            text = ""
        if "--no-preflight" in text:
            return True
    args = _usbmuxd_args()
    return args is not None and ("--no-preflight" in args or "-p" in args)


def _install_usbmuxd_dropin(prefix):
    progress(f"configuring usbmuxd for SSH ramdisks ({USBMUXD_DROPIN})")
    with tempfile.NamedTemporaryFile() as dropin:
        dropin.write(USBMUXD_DROPIN_TEXT.encode())
        dropin.flush()
        run(prefix + ["install", "-D", "-m", "0644", dropin.name,
                      str(USBMUXD_DROPIN)])
    systemctl = shutil.which("systemctl")
    if systemctl:
        run(prefix + [systemctl, "daemon-reload"])
        run(prefix + [systemctl, "restart", "usbmuxd"])
    else:
        print("Restart usbmuxd to apply the --no-preflight setting.")


def _missing_packages():
    missing = []
    if not usbmuxd_installed() and usbmuxd_socket() is None:
        missing.append("usbmuxd")
    for library, soname, package in (
            ("curl", "libcurl.so.4", "libcurl4"),
            ("ssl", "libssl.so.3", "libssl3"),
            ("crypto", "libcrypto.so.3", "libssl3"),
            ("z", "libz.so.1", "zlib1g"),
            ("stdc++", "libstdc++.so.6", "libstdc++6"),
            ("gcc_s", "libgcc_s.so.1", "libgcc-s1"),
            ("usb-1.0", "libusb-1.0.so.0", "libusb-1.0-0"),
            ("readline", "libreadline.so.8", "libreadline8")):
        if not has_library(library, soname):
            missing.append(package)
    if any(shutil.which(name) is None for name in ("ssh", "scp", "sftp")):
        missing.append("openssh-client")
    if shutil.which("ps") is None:
        missing.append("procps")
    return sorted(set(missing))


def _privilege_prefix():
    if os.geteuid() == 0:
        return []
    sudo = shutil.which("sudo")
    if sudo:
        return [sudo]
    raise RuntimeError("--install requires root or sudo")


def _install_rule(prefix):
    progress(f"installing USB access rule {UDEV_PATH}")
    with tempfile.NamedTemporaryFile() as rule:
        rule.write(UDEV_RULE)
        rule.flush()
        run(prefix + ["install", "-m", "0644", rule.name, str(UDEV_PATH)])
    udevadm = shutil.which("udevadm")
    if udevadm:
        run(prefix + [udevadm, "control", "--reload-rules"])
        run(prefix + [udevadm, "trigger"])


def setup_host(install=False):
    """Report or install the Linux host dependencies needed by the workflow."""
    platform_name, arch = host_platform()
    if platform_name != "linux":
        print("Host setup is only required on Linux; macOS uses the bundled "
              "runtime unchanged.")
        return

    missing = _missing_packages()
    rule_needed = not _apple_rule_present()
    preflight_needed = usbmuxd_installed() and not usbmuxd_preflight_configured()
    print(f"host: {platform_name}/{arch}")
    for package in missing:
        print(f"missing package: {package}")
    if rule_needed:
        print(f"missing USB access rule: {UDEV_PATH}")
    if preflight_needed:
        print("usbmuxd is not configured with --no-preflight; SSH ramdisk "
              "devices will not be visible to iproxy")
    if not missing and not rule_needed and not preflight_needed:
        print("Linux host dependencies are complete.")
        return

    if not install:
        print("Install the missing host pieces with:")
        print("  ./qwqramdisk setup --install")
        if missing:
            print("  or: sudo apt-get install " + " ".join(missing))
        if rule_needed:
            print("  or: install a udev rule granting access to Apple USB "
                  "devices (idVendor 05ac)")
        if preflight_needed:
            print(f"  or: add --no-preflight to usbmuxd "
                  f"(drop-in {USBMUXD_DROPIN})")
        return

    prefix = _privilege_prefix()
    if missing:
        if shutil.which("apt-get") is None:
            raise RuntimeError(
                "automatic install needs apt-get; install these packages "
                f"with your package manager: {', '.join(missing)}")
        progress("installing " + ", ".join(missing))
        run(prefix + ["apt-get", "install", "-y", *missing])
    if rule_needed:
        _install_rule(prefix)
    if preflight_needed:
        _install_usbmuxd_dropin(prefix)
    print("Linux host dependencies are complete.")
