"""Check pgvector 0.8.7 HNSW heap TIDs against the heap after the timer stops."""
import re
import struct


def verify_index(sql):
    name = "passages_embedding_hnsw"
    sql("CREATE EXTENSION IF NOT EXISTS pageinspect")
    meta = bytes.fromhex(sql(f"SELECT encode(get_raw_page('{name}',0),'hex')"))
    page_size = int(sql("SHOW block_size"))
    assert len(meta) == page_size and page_size == 8192
    magic, version, dim, m, ef = struct.unpack_from("<IIIHH", meta, 24)
    assert (magic, version, dim, m, ef) == (0xA953A953, 1, 384, 16, 64)
    pages = sql(f"""
        SELECT encode(get_raw_page('{name}',block),'hex')
        FROM generate_series(1,pg_relation_size('{name}')/{page_size}-1) AS block
    """)
    indexed = set()
    element_count = 0
    for line in pages.splitlines():
        page = bytes.fromhex(line)
        lower, upper, special = struct.unpack_from("<HHH", page, 12)
        assert 24 <= lower <= upper <= special < len(page) and (lower - 24) % 4 == 0
        assert struct.unpack_from("<H", page, special + 6)[0] == 0xFF90
        for (item,) in struct.iter_unpack("<I", page[24:lower]):
            position, flags, length = item & 0x7fff, (item >> 15) & 3, item >> 17
            assert flags == 1 and upper <= position < position + length <= special
            if page[position] == 2:  # neighbor tuple, stored separately
                continue
            assert page[position] == 1 and page[position + 2] == 0 and length >= 64
            element_count += 1
            for high, low, offset in struct.iter_unpack("<HHH", page[position + 4:position + 64]):
                if offset == 0:  # ItemPointerSetInvalid terminates the table TIDs
                    break
                tid = (high << 16 | low, offset)
                assert tid not in indexed
                indexed.add(tid)
    heap = set()
    for line in sql("SELECT ctid FROM passages").splitlines():
        match = re.fullmatch(r"\((\d+),(\d+)\)", line)
        assert match
        heap.add(tuple(map(int, match.groups())))
    assert indexed == heap and heap
    return dict(m=m, efConstruction=ef, dimensions=dim, elementCount=element_count,
                indexedHeapRows=len(indexed), heapRows=len(heap), mismatches=0)
