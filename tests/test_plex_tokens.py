import json
import struct
import unittest
from unittest.mock import patch

from omapill import plexamp

OLD, NEW = "A" * 20, "B" * 20
ACCOUNT = b"_https://app.plexamp.com\x00\x01account"


def varint(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def account(token):
    return b"\x01" + json.dumps({"accessToken": token}).encode()


def batch(sequence, values):
    out = struct.pack("<QI", sequence, len(values))
    for key, value in values:
        out += bytes([0 if value is None else 1]) + varint(len(key)) + key
        if value is not None:
            out += varint(len(value)) + value
    return out


def record(data, kind=1):
    return struct.pack("<IHB", 0, len(data), kind) + data


def table_block(sequence, key, value):
    internal = key + struct.pack("<Q", (sequence << 8) | (0 if value is None else 1))
    value = value or b""
    return b"\x00" + varint(len(internal)) + varint(len(value)) + internal + value + struct.pack("<II", 0, 1)


def discover(logs, tables=None):
    tables = tables or {}
    files = dict(logs, **tables)
    with patch("omapill.plexamp.glob.glob", side_effect=lambda pattern: list(logs if pattern.endswith(".log") else tables)), \
         patch("omapill.plexamp.Path.read_bytes", autospec=True, side_effect=lambda p: files[str(p)]), \
         patch("omapill.plexamp._table_blocks", side_effect=lambda data: [data]):
        return plexamp.find_token("/fixture")



class PlexTokenTests(unittest.TestCase):
    def test_latest_write_in_one_log_wins(self):
        log = record(batch(10, [(ACCOUNT, account(OLD)), (ACCOUNT, account(NEW))]))
        assert discover({"/fixture/000003.log": log}) == NEW


    def test_sequence_wins_across_files_and_table_records(self):
        logs = {"/fixture/000999.log": record(batch(2, [(ACCOUNT, account(OLD))]))}
        tables = {"/fixture/000001.ldb": table_block(15, ACCOUNT, account(NEW))}
        assert discover(logs, tables) == NEW


    def test_delete_and_logout_overwrite_do_not_resurrect_old_token(self):
        old = {"/fixture/000001.ldb": table_block(5, ACCOUNT, account(OLD))}
        for value in (None, b'\x01{"user":null}'):
            assert discover({"/fixture/000002.log": record(batch(20, [(ACCOUNT, value)]))}, old) == ""
        assert discover({"/fixture/000001.log": record(batch(5, [(ACCOUNT, account(OLD))]))},
                        {"/fixture/000002.ldb": table_block(20, ACCOUNT, None)}) == ""


    def test_fragmented_and_utf16_account_write(self):
        value = b"\x00" + json.dumps({"accessToken": NEW}).encode("utf-16-le")
        data = batch(25, [(ACCOUNT, value)])
        assert discover({"/fixture/000001.log": record(data[:20], 2) + record(data[20:40], 3) + record(data[40:], 4)}) == NEW


    def test_truncated_latest_record_does_not_invent_a_write(self):
        good = record(batch(10, [(ACCOUNT, account(OLD))]))
        incomplete = record(batch(20, [(ACCOUNT, account(NEW))]))[:-5]
        assert discover({"/fixture/000001.log": good + incomplete}) == OLD


    def test_fragmented_record_across_physical_log_block_boundary(self):
        value = b"\x01" + json.dumps({"padding": "x" * 40000, "accessToken": NEW}).encode()
        data = batch(25, [(ACCOUNT, value)])
        log = record(data[:32761], 2) + record(data[32761:], 4)
        assert discover({"/fixture/000001.log": log}) == NEW


    def test_table_prefix_compression_reconstructs_account_key(self):
        old_key = ACCOUNT + struct.pack("<Q", (10 << 8) | 1)
        new_suffix = struct.pack("<Q", (20 << 8) | 1)
        old_value, new_value = account(OLD), account(NEW)
        first = b"\x00" + varint(len(old_key)) + varint(len(old_value)) + old_key + old_value
        second = varint(len(ACCOUNT)) + varint(8) + varint(len(new_value)) + new_suffix + new_value
        block = first + second + struct.pack("<II", 0, 1)
        assert discover({}, {"/fixture/000001.ldb": block}) == NEW
