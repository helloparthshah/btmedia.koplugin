"""Writes MANIFEST.txt: "<size>\t<path>" for every file the plugin needs, so
the plugin can tell when a copy to the Kindle lost files."""
import os
import sys

root = sys.argv[1] if len(sys.argv) > 1 else "."
lines = []
for top in ("daemon", "runtime"):
    for d, _, files in os.walk(os.path.join(root, top)):
        if "__pycache__" in d:
            continue
        for f in files:
            p = os.path.join(d, f)
            lines.append("%d\t%s" % (os.path.getsize(p), os.path.relpath(p, root)))
lines.sort(key=lambda l: l.split("\t")[1])
with open(os.path.join(root, "MANIFEST.txt"), "w") as out:
    out.write("\n".join(lines) + "\n")
print(len(lines), "files")
