"""Build one media-shipping chunk from the VM/Mac delta.

Usage: build_mincr.py <mac_list> <vm_list> <chunk_id> <max_files>
Writes /tmp/mincr-<id>.tar.zst and /tmp/mincr-<id>.list
Media files are content-addressed (filename == sha256), so verification
on the receiving side is: recompute sha256, compare to filename.
"""
import subprocess
import sys
import tarfile
import os

EXPORT = "/Users/devin/repos/Slipstream/data/exports/current"
BLOBS = "/Users/devin/repos/Slipstream/data/blobs"

def main():
    mac_list, vm_list, chunk_id, max_files = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    slice_base = int(sys.argv[5]) if len(sys.argv) > 5 else chunk_id
    with open(mac_list) as f:
        have = set(line.strip() for line in f if line.strip())
    with open(vm_list) as f:
        mine = sorted(line.strip() for line in f if line.strip())
    delta = [p for p in mine if p not in have]
    print(f"delta total: {len(delta)}")
    # chunks are deterministic: chunk_id slices into the delta
    start = slice_base * max_files
    chunk = delta[start:start + max_files]
    print(f"chunk {chunk_id}: {len(chunk)} files (delta[{start}:{start+max_files}])")
    if not chunk:
        print("EMPTY")
        return
    listpath = f"/tmp/mincr-{chunk_id}.list"
    with open(listpath, "w") as f:
        for rel in chunk:
            f.write(f"media/blobs/{rel}\n")
    out = f"/tmp/mincr-{chunk_id}.tar.zst"
    # stream tar straight into zstd: peak disk = compressed output only
    zproc = subprocess.Popen(["zstd", "-5", "-T4", "-o", out], stdin=subprocess.PIPE)
    with tarfile.open(fileobj=zproc.stdin, mode="w|") as tar:
        for rel in chunk:
            full = os.path.join(EXPORT, "media/blobs", rel)
            if not os.path.exists(full):
                full = os.path.join(BLOBS, rel)
            if os.path.exists(full):
                tar.add(full, arcname=f"blobs/{rel}", recursive=False)
    zproc.stdin.close()
    rc = zproc.wait()
    if rc != 0:
        raise SystemExit(f"zstd failed rc={rc}")
    zsz = os.path.getsize(out)
    print(f"built {out} zst={zsz}")
    print("BUILD-DONE")

if __name__ == "__main__":
    main()
