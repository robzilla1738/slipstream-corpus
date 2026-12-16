#!/usr/bin/env python3
"""Build an offload increment from unshipped export media. Usage: build_increment.py [limit_bytes]"""
import sys, json, sqlite3, tarfile, subprocess
sys.path.insert(0, 'src')
import offload
from util import sha256_file, utc_now

def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 800_000_000
    state = offload.load_state()
    shipped = set(state['shipped'].keys())
    conn = sqlite3.connect('state/ledger.sqlite3', timeout=20)
    rows = conn.execute("SELECT file FROM export_media ORDER BY exported_at").fetchall()
    conn.close()
    print(f"ledger rows: {len(rows)}", flush=True)
    incr_id = f"incr-{len(state['increments'])+1:04d}"
    incr_dir = offload.INCR_ROOT / incr_id
    incr_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    tar_path = incr_dir / f"{incr_id}.tar"
    total = missing = 0
    with tarfile.open(tar_path, "w") as tf:
        for (rel0,) in rows:
            rel = rel0[len("media/"):] if rel0.startswith("media/") else rel0
            if rel in shipped:
                continue
            path = offload.EXPORT_MEDIA / rel
            if not path.exists():
                missing += 1
                continue
            size = path.stat().st_size
            if total + size > limit and manifest:
                break
            digest = sha256_file(path)
            manifest.append({"file": rel, "sha256": digest, "bytes": size})
            tf.add(path, arcname=f"media/{rel}")
            total += size
    print(f"staged {len(manifest)} files {total/1e9:.2f}GB, missing {missing}", flush=True)
    mp = incr_dir / "manifest.json"
    mp.write_text(json.dumps({"increment": incr_id, "created_at": utc_now(), "files": manifest}))
    with tarfile.open(tar_path, "a") as tf:
        tf.add(mp, arcname="manifest.json")
    subprocess.run(["zstd", "-3", "-f", str(tar_path), "-o", str(incr_dir / f"{incr_id}.tar.zst")], check=True)
    tar_path.unlink()
    sha = sha256_file(incr_dir / f"{incr_id}.tar.zst")
    print(f"built {incr_id} sha {sha[:16]}", flush=True)
    print("BUILD-DONE", flush=True)

if __name__ == "__main__":
    main()
