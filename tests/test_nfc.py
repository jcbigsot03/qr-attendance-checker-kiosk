import unittest
from unittest.mock import MagicMock, patch
import hmac
import hashlib
import time
import threading

import webapp_scanner


class NfcConfigAndHashingTests(unittest.TestCase):
    def setUp(self):
        self.test_secret = "test_super_secret_key_2026_at_least_16_chars"

    # -------------------------------------------------------------
    # 1. HASHING: Correctness & Determinism
    # -------------------------------------------------------------
    def test_hash_nfc_uid_correct_hmac(self):
        """hash_nfc_uid produces exact HMAC-SHA256 hex digest for given UID and secret."""
        raw_uid = "04A1B2C3D4"
        expected = hmac.new(
            self.test_secret.encode('utf-8'),
            raw_uid.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()

        result = webapp_scanner.hash_nfc_uid(raw_uid, secret=self.test_secret)
        self.assertEqual(result, expected)

    # -------------------------------------------------------------
    # 2. HASHING: UID Normalization (Spaces, Colons, Hyphens, Case)
    # -------------------------------------------------------------
    def test_hash_nfc_uid_normalization(self):
        """Case variations, spaces, colons, and hyphens produce identical hashes."""
        base_hash = webapp_scanner.hash_nfc_uid("04A1B2C3D4", secret=self.test_secret)

        # Lowercase
        self.assertEqual(webapp_scanner.hash_nfc_uid("04a1b2c3d4", secret=self.test_secret), base_hash)
        # Colon-separated
        self.assertEqual(webapp_scanner.hash_nfc_uid("04:A1:B2:C3:D4", secret=self.test_secret), base_hash)
        self.assertEqual(webapp_scanner.hash_nfc_uid("04:a1:b2:c3:d4", secret=self.test_secret), base_hash)
        # Hyphen-separated
        self.assertEqual(webapp_scanner.hash_nfc_uid("04-A1-B2-C3-D4", secret=self.test_secret), base_hash)
        self.assertEqual(webapp_scanner.hash_nfc_uid("04-a1-b2-c3-d4", secret=self.test_secret), base_hash)
        # Space-separated & padded
        self.assertEqual(webapp_scanner.hash_nfc_uid("  04 a1 b2-c3:d4  ", secret=self.test_secret), base_hash)

    # -------------------------------------------------------------
    # 3. HASHING: Secret Validation & Edge Cases
    # -------------------------------------------------------------
    def test_hash_nfc_uid_empty_and_none(self):
        """None or empty UID returns None."""
        self.assertIsNone(webapp_scanner.hash_nfc_uid(None, secret=self.test_secret))
        self.assertIsNone(webapp_scanner.hash_nfc_uid("", secret=self.test_secret))
        self.assertIsNone(webapp_scanner.hash_nfc_uid("   ", secret=self.test_secret))

    def test_hash_nfc_uid_short_secret_raises_value_error(self):
        """Secret shorter than 16 characters or missing raises ValueError."""
        with self.assertRaises(ValueError):
            webapp_scanner.hash_nfc_uid("04A1B2C3D4", secret="short_key_123")
        with patch.object(webapp_scanner, 'NFC_SECRET', ''):
            with self.assertRaises(ValueError):
                webapp_scanner.hash_nfc_uid("04A1B2C3D4", secret=None)

    def test_hash_nfc_uid_uniqueness(self):
        """Different UIDs generate distinct hashes."""
        h1 = webapp_scanner.hash_nfc_uid("04A1B2C3D4", secret=self.test_secret)
        h2 = webapp_scanner.hash_nfc_uid("04A1B2C3D5", secret=self.test_secret)
        self.assertNotEqual(h1, h2)

    # -------------------------------------------------------------
    # 4. AUTHORIZATION: Loopback & Token Rules
    # -------------------------------------------------------------
    def test_is_localhost_loopback_unconditional(self):
        """Loopback addresses (IPv4, IPv6, IPv4-mapped) are allowed without a token even if token is configured."""
        with patch.object(webapp_scanner, 'NFC_SHARED_TOKEN', 'token_configured_123'):
            # IPv4 loopback
            self.assertTrue(webapp_scanner.is_localhost_or_authorized(MagicMock(remote_addr='127.0.0.1', headers={})))
            # IPv6 loopback
            self.assertTrue(webapp_scanner.is_localhost_or_authorized(MagicMock(remote_addr='::1', headers={})))
            # IPv4-mapped IPv6 loopback
            self.assertTrue(webapp_scanner.is_localhost_or_authorized(MagicMock(remote_addr='::ffff:127.0.0.1', headers={})))

    def test_is_localhost_non_loopback_requires_token(self):
        """Non-loopback IPs require valid token from X-NFC-Token or Authorization: Bearer."""
        secret_token = "my_custom_nfc_token_999"
        with patch.object(webapp_scanner, 'NFC_SHARED_TOKEN', secret_token):
            # Non-loopback without token -> Rejected
            req_no_token = MagicMock(remote_addr='192.168.1.100', headers={})
            self.assertFalse(webapp_scanner.is_localhost_or_authorized(req_no_token))

            # Non-loopback with X-NFC-Token -> Authorized
            req_nfc_header = MagicMock(remote_addr='192.168.1.100', headers={'X-NFC-Token': secret_token})
            self.assertTrue(webapp_scanner.is_localhost_or_authorized(req_nfc_header))

            # Non-loopback with Authorization: Bearer -> Authorized
            req_bearer = MagicMock(remote_addr='192.168.1.100', headers={'Authorization': f'Bearer {secret_token}'})
            self.assertTrue(webapp_scanner.is_localhost_or_authorized(req_bearer))

            # Non-loopback with wrong token -> Rejected
            req_wrong = MagicMock(remote_addr='192.168.1.100', headers={'X-NFC-Token': 'wrong'})
            self.assertFalse(webapp_scanner.is_localhost_or_authorized(req_wrong))

            # Non-loopback with spoofed X-Forwarded-For -> Rejected (remote_addr checked only)
            req_spoof = MagicMock(remote_addr='192.168.1.100', headers={'X-Forwarded-For': '127.0.0.1'})
            self.assertFalse(webapp_scanner.is_localhost_or_authorized(req_spoof))

    def test_is_localhost_non_loopback_rejected_when_token_unset(self):
        """When NFC_SHARED_TOKEN is unset, non-loopback requests are unconditionally rejected."""
        with patch.object(webapp_scanner, 'NFC_SHARED_TOKEN', ''):
            req_remote = MagicMock(remote_addr='192.168.1.100', headers={})
            self.assertFalse(webapp_scanner.is_localhost_or_authorized(req_remote))


class NfcTimeoutRoutesTests(unittest.TestCase):
    def setUp(self):
        webapp_scanner.attendance_data.clear()
        webapp_scanner.latest_timeout_event = None
        webapp_scanner.total_scans = 0
        webapp_scanner.error_scans = 0
        webapp_scanner.last_scan_message = "SYSTEM READY\nAwaiting Scan..."

        self.mock_db = MagicMock()
        self.mock_collection = MagicMock()
        self.mock_doc_ref = MagicMock()
        self.mock_db.collection.return_value = self.mock_collection
        self.mock_collection.document.return_value = self.mock_doc_ref
        self.mock_collection.where.return_value.get.return_value = []

        self.db_patcher = patch.object(webapp_scanner, 'db', self.mock_db)
        self.db_patcher.start()

        self.test_secret = "test_super_secret_key_2026_at_least_16_chars"
        self.secret_patcher = patch.object(webapp_scanner, 'NFC_SECRET', self.test_secret)
        self.enabled_patcher = patch.object(webapp_scanner, 'NFC_ENABLED', True)
        self.secret_patcher.start()
        self.enabled_patcher.start()

        webapp_scanner.app.testing = True
        self.client = webapp_scanner.app.test_client()

    def tearDown(self):
        self.enabled_patcher.stop()
        self.secret_patcher.stop()
        self.db_patcher.stop()

    # -------------------------------------------------------------
    # 5. NFC TIMEOUT: Active Attendee (Success)
    # -------------------------------------------------------------
    def test_nfc_timeout_success(self):
        """Active attendee card tap returns 200, sets latest_timeout_event, updates Firestore."""
        raw_card_uid = "04A1B2C3D4"
        card_hash = webapp_scanner.hash_nfc_uid(raw_card_uid, secret=self.test_secret)

        webapp_scanner.attendance_data.append({
            'record_id': 'NFC_REC_001',
            'name': 'Cardholder Juan',
            'org': 'BSIT',
            'user_id': '2023-NFC-01',
            'email': 'juan@test.com',
            'time_in': '2026-10-09 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'nfc_uid_hash': card_hash,
            'raw_data': 'NFC_REC_001'
        })

        resp = self.client.post(
            '/api/nfc_timeout',
            environ_base={'REMOTE_ADDR': '127.0.0.1'},
            json={'raw_uid': raw_card_uid}
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['attendee_name'], 'Cardholder Juan')
        # Raw card UID must never be echoed in response
        self.assertNotIn(raw_card_uid, str(data))

        # Memory state assertions
        entry = webapp_scanner.attendance_data[0]
        self.assertEqual(entry['status'], 'Timed Out')
        self.assertNotEqual(entry['time_out'], '-')
        self.assertEqual(webapp_scanner.total_scans, 1)
        self.assertEqual(webapp_scanner.error_scans, 0)

        # Event popup assertions: raw UID must not be in event id
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'success')
        self.assertEqual(webapp_scanner.latest_timeout_event['name'], 'Cardholder Juan')
        self.assertEqual(webapp_scanner.latest_timeout_event['id'], '2023-NFC-01')

        # Firestore write assertion
        self.mock_collection.document.assert_called_with('NFC_REC_001')
        self.mock_doc_ref.update.assert_called_once_with({
            'time_out': entry['time_out'],
            'status': 'Timed Out'
        }, timeout=5.0)

    # -------------------------------------------------------------
    # 6. NFC TIMEOUT: Already Timed Out
    # -------------------------------------------------------------
    def test_nfc_timeout_already_timed_out(self):
        """Card tap for attendee already timed out returns 400, sets already event, increments error_scans."""
        raw_card_uid = "04B2C3D4E5"
        card_hash = webapp_scanner.hash_nfc_uid(raw_card_uid, secret=self.test_secret)
        orig_timeout = '2026-10-09 10:30:00 AM'

        webapp_scanner.attendance_data.append({
            'record_id': 'NFC_REC_002',
            'name': 'Already Timed Out User',
            'org': 'BSCS',
            'user_id': '2023-NFC-02',
            'email': 'user2@test.com',
            'time_in': '2026-10-09 08:00:00 AM',
            'time_out': orig_timeout,
            'status': 'Timed Out',
            'nfc_uid_hash': card_hash,
            'raw_data': 'NFC_REC_002'
        })

        resp = self.client.post(
            '/api/nfc_timeout',
            environ_base={'REMOTE_ADDR': '127.0.0.1'},
            json={'raw_uid': raw_card_uid}
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(data['success'])
        self.assertEqual(data['status'], 'already')
        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 1)

        # Event popup assertions
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'already')
        self.assertEqual(webapp_scanner.latest_timeout_event['time_out'], orig_timeout)
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 7. NFC TIMEOUT: Prefer-Inside Over Older Timed-Out Record
    # -------------------------------------------------------------
    def test_nfc_timeout_prefer_inside_over_older_record(self):
        """Card lookup prefers most recent record with status 'Inside' over older 'Timed Out' record for same card."""
        raw_card_uid = "04C3D4E5F6"
        card_hash = webapp_scanner.hash_nfc_uid(raw_card_uid, secret=self.test_secret)

        # Older record: Timed out earlier
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_OLD',
            'name': 'Repeat Attendee',
            'org': 'CpE',
            'user_id': '2023-NFC-03',
            'time_in': '2026-10-08 08:00:00 AM',
            'time_out': '2026-10-08 05:00:00 PM',
            'status': 'Timed Out',
            'nfc_uid_hash': card_hash
        })
        # Newer active record: Inside
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_NEW',
            'name': 'Repeat Attendee',
            'org': 'CpE',
            'user_id': '2023-NFC-03',
            'time_in': '2026-10-09 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'nfc_uid_hash': card_hash
        })

        resp = self.client.post(
            '/api/nfc_timeout',
            environ_base={'REMOTE_ADDR': '127.0.0.1'},
            json={'raw_uid': raw_card_uid}
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'success')

        # Assert REC_NEW was updated, not REC_OLD
        self.assertEqual(webapp_scanner.attendance_data[0]['status'], 'Timed Out')
        self.assertEqual(webapp_scanner.attendance_data[0]['time_out'], '2026-10-08 05:00:00 PM')
        self.assertEqual(webapp_scanner.attendance_data[1]['status'], 'Timed Out')
        self.assertNotEqual(webapp_scanner.attendance_data[1]['time_out'], '-')
        self.mock_collection.document.assert_called_with('REC_NEW')
        self.mock_doc_ref.update.assert_called_once()

    # -------------------------------------------------------------
    # 8. NFC TIMEOUT: Unregistered Card (Not Found)
    # -------------------------------------------------------------
    def test_nfc_timeout_unregistered(self):
        """Unlinked card tap returns 404, sets not_found popup with generic id NFC-UNLINKED."""
        raw_card_uid = "04UNKNOWN99"

        resp = self.client.post(
            '/api/nfc_timeout',
            environ_base={'REMOTE_ADDR': '127.0.0.1'},
            json={'raw_uid': raw_card_uid}
        )
        data = resp.get_json()

        self.assertEqual(resp.status_code, 404)
        self.assertFalse(data['success'])
        self.assertEqual(data['status'], 'not_found')
        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 1)

        # Ensure no raw UID in event popup
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'not_found')
        self.assertEqual(webapp_scanner.latest_timeout_event['name'], 'Unregistered Card')
        self.assertEqual(webapp_scanner.latest_timeout_event['id'], 'NFC-UNLINKED')
        self.assertNotIn(raw_card_uid, str(webapp_scanner.latest_timeout_event))
        self.assertNotIn(raw_card_uid, str(data))

    # -------------------------------------------------------------
    # 9. NFC TIMEOUT: Disabled Mode
    # -------------------------------------------------------------
    def test_nfc_routes_disabled_mode(self):
        """When NFC_ENABLED is False, all three NFC routes return 404."""
        with patch.object(webapp_scanner, 'NFC_ENABLED', False):
            resp_timeout = self.client.post(
                '/api/nfc_timeout',
                environ_base={'REMOTE_ADDR': '127.0.0.1'},
                json={'raw_uid': '04A1B2C3D4'}
            )
            self.assertEqual(resp_timeout.status_code, 404)

            resp_status = self.client.get(
                '/api/nfc_status',
                environ_base={'REMOTE_ADDR': '127.0.0.1'}
            )
            self.assertEqual(resp_status.status_code, 404)

            resp_clear = self.client.post(
                '/api/nfc_clear_pending',
                environ_base={'REMOTE_ADDR': '127.0.0.1'}
            )
            self.assertEqual(resp_clear.status_code, 404)

    # -------------------------------------------------------------
    # 10. NFC TIMEOUT: Unauthorized IP
    # -------------------------------------------------------------
    def test_nfc_routes_unauthorized_ip(self):
        """Requests from non-loopback IPs without valid token return 403."""
        resp = self.client.post(
            '/api/nfc_timeout',
            environ_base={'REMOTE_ADDR': '192.168.1.100'},
            json={'raw_uid': '04A1B2C3D4'}
        )
        self.assertEqual(resp.status_code, 403)

    # -------------------------------------------------------------
    # 11. NFC TIMEOUT: Concurrency Stress Test
    # -------------------------------------------------------------
    def test_nfc_timeout_concurrent_taps_same_card(self):
        """Two simultaneous card taps for the same active attendee result in exactly 1 scan and 1 Firestore update."""
        raw_card_uid = "04RACE123456"
        card_hash = webapp_scanner.hash_nfc_uid(raw_card_uid, secret=self.test_secret)

        for i in range(50):
            webapp_scanner.attendance_data.clear()
            webapp_scanner.total_scans = 0
            webapp_scanner.error_scans = 0
            self.mock_doc_ref.reset_mock()

            rec_id = f"REC_NFC_RACE_{i}"
            webapp_scanner.attendance_data.append({
                'record_id': rec_id,
                'name': f'NFC Race User {i}',
                'org': 'BSIT',
                'user_id': f'2023-RACE-{i}',
                'time_in': '2026-10-09 08:00:00 AM',
                'time_out': '-',
                'status': 'Inside',
                'nfc_uid_hash': card_hash
            })

            barrier = threading.Barrier(2)
            results = []

            def worker():
                barrier.wait(timeout=2.0)
                res = webapp_scanner.process_attendee_timeout(nfc_uid_hash=card_hash)
                results.append(res[0])

            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

            self.assertEqual(webapp_scanner.total_scans, 1, f"Iteration {i} failed: total_scans != 1")
            self.assertEqual(self.mock_doc_ref.update.call_count, 1, f"Iteration {i} failed: update call_count != 1")
            self.assertCountEqual(results, ['success', 'already'], f"Iteration {i} failed: results != [success, already]")

    # -------------------------------------------------------------
    # 12. NFC STATUS & CLEAR PENDING
    # -------------------------------------------------------------
    def test_nfc_status_and_clear_pending(self):
        """Status route returns card_pending boolean (never raw UID) and expires after 15s."""
        # Initially false
        webapp_scanner.pending_registration_uid = None
        webapp_scanner.pending_registration_time = 0.0

        resp = self.client.get('/api/nfc_status', environ_base={'REMOTE_ADDR': '127.0.0.1'})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()['card_pending'])

        # Set pending card
        webapp_scanner.pending_registration_uid = "hashed_card_uid_123"
        webapp_scanner.pending_registration_time = time.time()

        resp2 = self.client.get('/api/nfc_status', environ_base={'REMOTE_ADDR': '127.0.0.1'})
        data2 = resp2.get_json()
        self.assertTrue(data2['card_pending'])
        # Never leak hash or raw UID in status output
        self.assertNotIn("hashed_card_uid_123", str(data2))

        # Clear pending
        resp_clear = self.client.post('/api/nfc_clear_pending', environ_base={'REMOTE_ADDR': '127.0.0.1'})
        self.assertEqual(resp_clear.status_code, 200)
        self.assertIsNone(webapp_scanner.pending_registration_uid)

        resp3 = self.client.get('/api/nfc_status', environ_base={'REMOTE_ADDR': '127.0.0.1'})
        self.assertFalse(resp3.get_json()['card_pending'])

        # Expiry after 15s test
        webapp_scanner.pending_registration_uid = "hashed_card_uid_123"
        webapp_scanner.pending_registration_time = time.time() - 16.0  # Expired 16s ago

        resp4 = self.client.get('/api/nfc_status', environ_base={'REMOTE_ADDR': '127.0.0.1'})
        self.assertFalse(resp4.get_json()['card_pending'])
        self.assertIsNone(webapp_scanner.pending_registration_uid)


if __name__ == '__main__':
    unittest.main()
