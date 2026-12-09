#!/usr/bin/env python3
"""Build a test APK of the SXSG first-run launcher from what the repository holds (for CI: .github/workflows/android-apk.yml).

Same packaging as pack_sxsg_apk.py (the Java classes via javac + d8, the native host, libadrenotools, the overlay theme and the fonts, the
setup launcher as the entry point), but without the files that come from the player's own game dump: patches/sxsg_mods.bin and the shader
bundles. The APK therefore cannot unpack or run the game. It builds, installs and opens the setup screen, and it is signed with a key made
on the spot, under its own package name, so it never replaces an installed port.
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pack_sxsg_apk as P  # noqa: E402  (the Java build, the NDK's libc++ and the asset lists are shared with the release packer)

TEST_PACKAGE = "org.nx2a.t01005ea01c0fc000.ci"


def main() -> int:
    ap = argparse.ArgumentParser(description="Build a test APK of the setup launcher (no game files).")
    ap.add_argument("--libdmhost", type=Path, required=True)
    ap.add_argument("--adrenotools-dir", type=Path, required=True)
    ap.add_argument("--sdk-root", type=Path, required=True)
    ap.add_argument("--ndk", type=Path, required=True)
    ap.add_argument("--version-code", type=int, default=1)
    ap.add_argument("--version-name", default="1.00-ci")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    so_extra = [args.adrenotools_dir / n for n in P.ADRENOTOOLS_LIBS]
    for p in [args.libdmhost, *so_extra]:
        if not p.is_file():
            raise SystemExit(f"Missing build output: {p}")

    assets: list[tuple[str, Path]] = []
    for name in P.OVERLAY_FILES:
        p = P.THEMES_DIR / name
        if not p.is_file():
            raise SystemExit(f"Missing theme asset: {p}")
        assets.append((f"overlay/{name}", p))
    assets.extend(P.font_assets())

    with tempfile.TemporaryDirectory(prefix="sxsg-ci-apk-") as tmp:
        tmp_path = Path(tmp)
        dex = P.compile_dex(args.sdk_root, tmp_path)
        src_cxx, llvm_strip = P.find_ndk_cxx_tools(args.ndk)
        cxx_so = tmp_path / "libc++_shared.so"
        shutil.copyfile(src_cxx, cxx_so)
        subprocess.run([str(llvm_strip), "--strip-unneeded", str(cxx_so)], check=True)

        key = tmp_path / "ci-signing-key.json"   # does not exist yet: mkapk makes a new one for this build
        cmd = [
            sys.executable, str(P.MKAPK), str(args.libdmhost), str(args.out), str(key),
            "--package", TEST_PACKAGE,
            "--label", "SXSG Setup (CI test)",
            "--lib", "dmhost",
            "--version-code", str(args.version_code),
            "--version-name", args.version_name,
            "--landscape",
            "--dex", str(dex),
            "--activity", "org.nx2a.GameActivity",
            "--companion-program",
            "--setup-launcher",
            "--release",
        ]
        for aname, apath in assets:
            cmd += ["--asset", f"{aname}={apath}"]
        for so in [*so_extra, cxx_so]:
            cmd += ["--extra-so", str(so)]

        args.out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(cmd, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
