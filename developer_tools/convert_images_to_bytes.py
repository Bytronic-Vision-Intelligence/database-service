"""One-off: convert a table's base64 image text to raw bytes, in the binary packet database-service now stores.

Usage: python convert_images_to_bytes.py <database-service app dir> <db file> <table> <column> [<column> ...] [--apply]
Without --apply it only reports. With --apply it first copies the database to
<db file>.bak-<timestamp>-before-bytes (SQLite backup API), then converts every
text cell that is valid base64 (strips joined by "|"). Each conversion is checked
before it is written: re-encoding the bytes must give back the original text.
Run it with the stack stopped.
"""
import sqlite3
import sys
import time
from base64 import b64decode, b64encode

APP_DIR, DB, TABLE, *rest = sys.argv[1:]
APPLY = "--apply" in rest
COLUMNS = [c for c in rest if c != "--apply"]
sys.path.insert(0, APP_DIR)
from dependencies.mqtt.binary_image_packet_class import BinaryImagePacketClass  # noqa: E402

SEPARATOR = "|"


def to_packet(text: str, column: str) -> bytes | None:
    parts = text.split(SEPARATOR)
    try:
        strips = tuple(b64decode(p + "=" * (-len(p) % 4), validate=True) for p in parts)
    except ValueError:
        return None
    if SEPARATOR.join(b64encode(s).decode("ascii").rstrip("=") for s in strips) != SEPARATOR.join(p.rstrip("=") for p in parts):
        raise RuntimeError(f"{column}: round trip does not reproduce the stored text")
    packet = BinaryImagePacketClass(message_id=None, image_id=column, strips=strips).to_bytes()
    assert BinaryImagePacketClass.from_bytes(packet).strips == strips
    return packet


con = sqlite3.connect(DB)
size_before = con.execute("SELECT page_count * page_size FROM pragma_page_count(), pragma_page_size()").fetchone()[0]
if APPLY:
    backup = f"{DB}.bak-{time.strftime('%Y%m%d-%H%M%S')}-before-bytes"
    with sqlite3.connect(backup) as target:
        con.backup(target)
    print("backup:", backup)

converted, skipped, text_bytes, blob_bytes = 0, 0, 0, 0
updates = []
for column in COLUMNS:
    rows = con.execute(f'SELECT rowid, "{column}" FROM "{TABLE}" WHERE typeof("{column}") = \'text\'').fetchall()
    for rowid, text in rows:
        packet = to_packet(text, column) if text else None
        if packet is None:
            skipped += 1
            continue
        updates.append((column, packet, rowid))
        converted += 1
        text_bytes += len(text)
        blob_bytes += len(packet)
print(f"{converted} image cells to convert, {skipped} text cells left as they are; "
      f"{text_bytes / 1e6:.1f} MB of text -> {blob_bytes / 1e6:.1f} MB of bytes")

if APPLY and updates:
    with con:
        for column, packet, rowid in updates:
            con.execute(f'UPDATE "{TABLE}" SET "{column}" = ? WHERE rowid = ?', (packet, rowid))
    con.execute("VACUUM")
    left = sum(con.execute(f'SELECT count(*) FROM "{TABLE}" WHERE typeof("{c}") = \'text\'').fetchone()[0] for c in COLUMNS)
    blobs = sum(con.execute(f'SELECT count(*) FROM "{TABLE}" WHERE substr("{c}", 1, 4) = ?', (b"BIMG",)).fetchone()[0] for c in COLUMNS)
    size_after = con.execute("SELECT page_count * page_size FROM pragma_page_count(), pragma_page_size()").fetchone()[0]
    print(f"applied: {blobs} cells now hold image bytes, {left} text cells left; file {size_before / 1e6:.1f} -> {size_after / 1e6:.1f} MB")
con.close()
