import os
import tempfile
import unittest
import ssl
import urllib.request
from unittest.mock import MagicMock, patch
from omapill import plexamp

TIMELINE = """<MediaContainer commandID="3"><Timeline state="playing" duration="271387" time="1000" type="music" shuffle="1" repeat="2"
 machineIdentifier="abc" protocol="https" address="host.plex.direct" port="32400"><Track ratingKey="11219" grandparentRatingKey="11065"
 title="Gimme Shelter" grandparentTitle="The Rolling Stones" parentTitle="Let It Bleed" parentYear="1969" librarySectionID="3" userRating="10"/></Timeline>
 <Timeline type="video" state="stopped"/></MediaContainer>"""

def snappy_literal(data: bytes) -> bytes:
    # varint length + one literal element (len-1 < 60)
    assert len(data) <= 60
    return bytes([len(data)]) + bytes([(len(data) - 1) << 2]) + data

class PlexampTests(unittest.TestCase):
    def test_lan_timeline_accepts_advertised_plex_direct_alias(self):
        alias = "192-168-1-50.cert.plex.direct"
        resources = f'''<MediaContainer><Device clientIdentifier="trusted" provides="server">
        <Connection protocol="https" address="192.168.1.50" port="32400"
                    uri="https://{alias}:32400"/>
        </Device></MediaContainer>'''.encode()
        server = {"machineIdentifier": "trusted", "protocol": "http", "address": "192.168.1.50", "port": "32400"}
        with patch("omapill.plexamp._open") as transport:
            transport.return_value.__enter__.return_value.read.return_value = resources
            for protocol, address in (("http", "192.168.1.50"), ("https", "192.168.1.50"), ("https", alias)):
                with self.subTest(protocol=protocol, address=address):
                    trusted = plexamp.trusted_server(dict(server, protocol=protocol, address=address), "t" * 20)
                    self.assertEqual(trusted, dict(server, protocol="https", address=alias, port=32400))
            for change in ({"address": "192.168.1.51"}, {"port": "32401"}, {"machineIdentifier": "unknown"}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    plexamp.trusted_server(dict(server, **change), "t" * 20)

    def test_plaintext_server_is_rejected_before_sending_credentials(self):
        with patch("omapill.plexamp._open") as transport:
            transport.return_value.__enter__.return_value.read.return_value = b'{}'
            with self.assertRaises(ValueError):
                plexamp.Plex({"protocol": "http", "address": "192.168.1.50"}, "t" * 20).rating("1")
            transport.assert_not_called()

    def test_transport_verifies_tls_and_rejects_redirects(self):
        opener = MagicMock()
        with patch("urllib.request.build_opener", return_value=opener) as build, \
             patch("urllib.request.urlopen", side_effect=AssertionError("unsafe transport")):
            plexamp._open(urllib.request.Request("https://trusted.plex.direct/"))
        handlers = build.call_args.args
        tls = next(h for h in handlers if isinstance(h, urllib.request.HTTPSHandler))
        self.assertEqual(tls._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(tls._context.check_hostname)
        redirect = next(h for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
        for url in ("https://attacker.example/", "http://trusted.plex.direct/"):
            with self.assertRaises(ValueError):
                redirect.redirect_request(urllib.request.Request("https://trusted.plex.direct/"), None, 302, "Found", {}, url)

    def test_parse_timeline(self):
        t = plexamp.parse_timeline(TIMELINE)
        self.assertEqual((t["state"], t["shuffle"], t["repeat"], t["server"]["address"]), ("playing", True, 2, "host.plex.direct"))
        self.assertEqual((t["track"]["title"], t["track"]["artist"], t["track"]["album"], t["track"]["artistKey"], t["track"]["userRating"]),
                         ("Gimme Shelter", "The Rolling Stones", "Let It Bleed", "11065", 10.0))
        self.assertIsNone(plexamp.parse_timeline("<MediaContainer/>"))
    def test_unsnappy_literal_and_copy(self):
        self.assertEqual(plexamp.unsnappy(snappy_literal(b"abcd")), b"abcd")
        # "abcdabcd": literal "abcd" then copy (kind 1) len 4 offset 4
        self.assertEqual(plexamp.unsnappy(bytes([8, 3 << 2]) + b"abcd" + bytes([0b000_000_01, 4])), b"abcdabcd")
        with self.assertRaises(ValueError): plexamp.unsnappy(bytes([4, 0b01, 9]))
    def test_find_token_from_log(self):
        from pathlib import Path
        from test_plex_tokens import ACCOUNT, account, batch, record
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "000003.log"
            log.write_bytes(record(batch(1, [(ACCOUNT, account("AbCdEfGhIjKlMnOpQrSt"))])))
            self.assertEqual(plexamp.find_token(tmp), "AbCdEfGhIjKlMnOpQrSt")
            log.write_bytes(b'nothing here')
            self.assertEqual(plexamp.find_token(tmp), "")
    def test_play_rejects_unknown_kinds(self):
        plex = plexamp.Plex({"address": "h", "machineIdentifier": "m"}, "t" * 20)
        with self.assertRaises(ValueError): plex.play("album", "/library/metadata/1")
        with self.assertRaises(ValueError): plexamp.Plex({"address": ""}, "t")
