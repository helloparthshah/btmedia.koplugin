"""Run by the target Python 3.12: packs the standard library and the pure
Python packages into zips of compiled .pyc files, and removes the sources."""
import os
import shutil
import sys
import zipfile

rt = sys.argv[1]
stdlib = os.path.join(rt, "usr/lib/python3.12")
dist = os.path.join(rt, "usr/lib/python3/dist-packages")
NATIVE = ("cryptography", "cffi", "_cffi_backend")  # keep: compiled extensions


def pack(zip_path, root, names):
    with zipfile.PyZipFile(zip_path, "w", optimize=0) as z:
        for name in sorted(names):
            path = os.path.join(root, name)
            if os.path.isdir(path):
                if os.path.exists(os.path.join(path, "__init__.py")):
                    z.writepy(path)
                else:
                    # namespace-style folder: add each module/package inside
                    for sub in sorted(os.listdir(path)):
                        z.writepy(os.path.join(path, sub), basename=name)
            elif name.endswith(".py"):
                z.writepy(path)


skip = {"lib-dynload", "site-packages", "__pycache__", "config-3.12-arm-linux-gnueabihf"}
names = [n for n in os.listdir(stdlib) if n not in skip]
pack(os.path.join(rt, "usr/lib/python312.zip"), stdlib, names)
for n in names:
    p = os.path.join(stdlib, n)
    shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)

pure = [n for n in os.listdir(dist) if not n.startswith(NATIVE) and not n.endswith(".dist-info")
        and (n.endswith(".py") or os.path.isdir(os.path.join(dist, n)))]
pack(os.path.join(rt, "usr/lib/packages.zip"), dist, pure)
for n in pure:
    p = os.path.join(dist, n)
    shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
for n in os.listdir(dist):
    if n.endswith(".dist-info"):
        shutil.rmtree(os.path.join(dist, n))
print("packed", len(names), "stdlib entries and", len(pure), "packages")
