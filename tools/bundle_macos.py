#!/usr/bin/env python3
"""Put mpv and a Python interpreter inside "TV Launcher.app", with every Homebrew library they need, so the app runs on a Mac without Homebrew.
usage: bundle_macos.py <App.app>     (called by mac/make_app.sh; needs `brew install mpv python3`, Xcode's command line tools, and an Apple-silicon or Intel Mac of the same kind it will run on)

How: copy mpv and the python framework into the app, then copy every non-system library they load (found with `otool -L`, again and again for those
libraries) into Contents/Frameworks, and point each reference at the copy relative to the file that holds it (@loader_path). Apple's own libraries
(/usr/lib, /System) stay where they are. Finally every file is signed ad hoc: Apple-silicon Macs refuse to run unsigned or modified binaries."""
import os
import shutil
import subprocess
import sys

SYSTEM = ("/usr/lib/", "/System/")
DROP = ("test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "__pycache__", "site-packages")


def run(*a):
    return subprocess.run(a, check=True, capture_output=True, text=True).stdout


def is_macho(path):
    try:
        with open(path, "rb") as f:
            return f.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf")
    except OSError:
        return False


def deps(path):
    out = run("otool", "-L", path).splitlines()[1:]
    return [ln.split(" (")[0].strip() for ln in out]


def main(app):
    res, fw = os.path.join(app, "Contents/Resources"), os.path.join(app, "Contents/Frameworks")
    os.makedirs(fw, exist_ok=True)
    os.makedirs(os.path.join(res, "bin"), exist_ok=True)

    mpv = os.path.realpath(shutil.which("mpv"))
    shutil.copy2(mpv, os.path.join(res, "bin/mpv"))
    py = next((p for p in (os.environ.get("TVL_BUNDLE_PYTHON"), "/opt/homebrew/bin/python3", "/usr/local/bin/python3") if p and os.path.exists(p)), None)
    if not py or "Frameworks/Python.framework" not in os.path.realpath(py):
        sys.exit("needs Homebrew's python (brew install python3), or TVL_BUNDLE_PYTHON=<python3 from a python.org / Homebrew framework build>")
    pyroot = os.path.dirname(os.path.dirname(os.path.realpath(py)))
    dest = os.path.join(res, "python")                  # a copy of the framework's Versions/3.x folder: its launcher finds the rest relative to itself
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(pyroot, dest, symlinks=False, ignore=lambda d, names: [n for n in names if n in DROP or n in ("include", "share", "Headers")])
    ver = next(n for n in os.listdir(os.path.join(dest, "lib")) if n.startswith("python3."))
    for n in os.listdir(os.path.join(dest, "bin")):    # keep the one real interpreter only
        if n != ver:
            os.remove(os.path.join(dest, "bin", n))
    os.symlink(ver, os.path.join(dest, "bin/python3"))
    pyreal = os.path.realpath(pyroot)
    os.remove(os.path.join(dest, "lib/libpython" + ver[6:] + ".dylib")) if os.path.exists(os.path.join(dest, "lib/libpython" + ver[6:] + ".dylib")) else None
    for n in os.listdir(os.path.join(dest, "lib", ver)):      # only for embedding python in other programs
        if n.startswith("config-"):
            shutil.rmtree(os.path.join(dest, "lib", ver, n))

    roots = []
    for base, _, files in os.walk(res):
        roots += [os.path.join(base, f) for f in files if not os.path.islink(os.path.join(base, f)) and is_macho(os.path.join(base, f))]

    def locate(dep, src):
        """Where a library a file loads really is (None: Apple's own, or not found)."""
        if dep.startswith(SYSTEM):
            return None
        if dep.startswith("@rpath/"):
            for d in (os.path.dirname(src), "/opt/homebrew/lib", "/usr/local/lib"):
                if os.path.exists(os.path.join(d, dep[7:])):
                    return os.path.realpath(os.path.join(d, dep[7:]))
            return None
        return os.path.realpath(dep) if dep.startswith("/") else None

    mapping = {}                                        # (file, reference) -> file inside the app that it should load
    sources = {f: f for f in roots}                     # file in the app -> where it was copied from (for @rpath lookups)
    queue = list(roots)
    copied = {}                                         # original library -> copy in Frameworks
    while queue:
        f = queue.pop()
        for d in deps(f):
            real = locate(d, sources[f])
            if not real:
                continue
            if real.startswith(pyreal + os.sep):        # the python library itself: already in the app, in its own folder
                mapping[(f, d)] = os.path.join(dest, os.path.relpath(real, pyreal))
                continue
            if real not in copied:
                target = os.path.join(fw, os.path.basename(real))
                shutil.copy2(real, target)
                os.chmod(target, 0o755)
                copied[real] = target
                sources[target] = real
                queue.append(target)
            mapping[(f, d)] = copied[real]
    files = roots + sorted(set(copied.values()))
    for f in files:
        changes = []
        for (src, d), target in mapping.items():
            if src == f:
                changes += ["-change", d, "@loader_path/" + os.path.relpath(target, os.path.dirname(f))]
        if f.startswith(fw):
            changes += ["-id", f"@loader_path/{os.path.basename(f)}"]
        if os.path.basename(f) == "Python" and f.startswith(dest):
            changes += ["-id", "@loader_path/Python"]
        if changes:
            run("install_name_tool", *changes, f)
    for f in files:
        run("codesign", "--force", "--sign", "-", f)
    done = copied
    size = sum(os.path.getsize(os.path.join(b, n)) for b, _, fs in os.walk(app) for n in fs) / 1e6
    print(f"bundled mpv and python {ver[6:]} with {len(done)} libraries ({size:.0f} MB)")


if __name__ == "__main__":
    main(sys.argv[1])
