import unittest
from unittest.mock import MagicMock, patch
import numpy as np

import webapp_scanner


class StopScannerLoop(BaseException):
    """Exception to break out of the infinite qr_scanner while loop cleanly in tests."""
    pass


class MockQrDecodedObject:
    def __init__(self, data_str):
        self.data = data_str.encode('utf-8')
        self.polygon = None
        self.rect = None
        self.points = None


class CharacterizationTimeoutTests(unittest.TestCase):
    def setUp(self):
        # Reset global system states in webapp_scanner
        webapp_scanner.attendance_data.clear()
        webapp_scanner.latest_timeout_event = None
        webapp_scanner.total_scans = 0
        webapp_scanner.error_scans = 0
        webapp_scanner.last_scan_message = "SYSTEM READY\nAwaiting Scan..."

        # Set up a fresh mock for Firestore client
        self.mock_db = MagicMock()
        self.mock_collection = MagicMock()
        self.mock_doc_ref = MagicMock()
        self.mock_db.collection.return_value = self.mock_collection
        self.mock_collection.document.return_value = self.mock_doc_ref

        # Patch db on webapp_scanner
        self.db_patcher = patch.object(webapp_scanner, 'db', self.mock_db)
        self.db_patcher.start()

        # Set up Flask test client
        webapp_scanner.app.testing = True
        self.client = webapp_scanner.app.test_client()

    def tearDown(self):
        self.db_patcher.stop()

    def _simulate_single_qr_scan(self, qr_payload):
        """Simulates exactly one frame iteration inside qr_scanner() loop."""
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'fake_jpeg_stream'
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        decoded = [MockQrDecodedObject(qr_payload)] if qr_payload else []

        with patch.object(webapp_scanner.urllib.request, 'urlopen', return_value=mock_resp), \
             patch.object(webapp_scanner.cv2, 'imdecode', return_value=dummy_frame), \
             patch.object(webapp_scanner.pyzbar, 'decode', return_value=decoded), \
             patch.object(webapp_scanner.time, 'sleep', side_effect=StopScannerLoop):
            try:
                webapp_scanner.qr_scanner()
            except StopScannerLoop:
                pass

    # -------------------------------------------------------------
    # 1. QR SCANNER: Active Attendee Time-Out (In-Memory)
    # -------------------------------------------------------------
    def test_qr_scan_active_attendee_in_memory_success(self):
        """Active attendee in attendance_data is marked Timed Out, increments total_scans, updates Firestore."""
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_001',
            'name': 'Juan Dela Cruz',
            'org': 'BSIT',
            'user_id': '2023-10001',
            'email': 'juan@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'raw_data': 'REC_001'
        })

        self._simulate_single_qr_scan('REC_001')

        # Memory state assertions
        entry = webapp_scanner.attendance_data[0]
        self.assertEqual(entry['status'], 'Timed Out')
        self.assertNotEqual(entry['time_out'], '-')
        self.assertEqual(webapp_scanner.total_scans, 1)
        self.assertEqual(webapp_scanner.error_scans, 0)
        self.assertTrue(webapp_scanner.last_scan_message.startswith('GOODBYE\n'))

        # Event popup state assertions
        self.assertIsNotNone(webapp_scanner.latest_timeout_event)
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'success')
        self.assertEqual(webapp_scanner.latest_timeout_event['name'], 'Juan Dela Cruz')
        self.assertEqual(webapp_scanner.latest_timeout_event['id'], '2023-10001')
        self.assertEqual(webapp_scanner.latest_timeout_event['time_out'], entry['time_out'])

        # Firestore write assertion
        self.mock_db.collection.assert_called_with('attendees')
        self.mock_collection.document.assert_called_with('REC_001')
        self.mock_doc_ref.update.assert_called_once_with({
            'time_out': entry['time_out'],
            'status': 'Timed Out'
        }, timeout=5.0)

    # -------------------------------------------------------------
    # 2. QR SCANNER: Active Attendee Lookup via Firestore
    # -------------------------------------------------------------
    def test_qr_scan_active_attendee_firestore_lookup_success(self):
        """Attendee not in attendance_data is fetched from Firestore, added to attendance_data, and timed out."""
        mock_doc = MagicMock()
        mock_doc.exists = True
        mock_doc.id = 'REC_FS_002'
        mock_doc.to_dict.return_value = {
            'first_name': 'Maria',
            'last_name': 'Santos',
            'org': 'BSCS',
            'student_id': '2023-10002',
            'email': 'maria@test.com',
            'time_in': '2026-10-07 09:00:00 AM',
            'time_out': '-',
            'status': 'Inside'
        }
        self.mock_doc_ref.get.return_value = mock_doc

        self._simulate_single_qr_scan('REC_FS_002')

        # Check memory has entry appended
        self.assertEqual(len(webapp_scanner.attendance_data), 1)
        entry = webapp_scanner.attendance_data[0]
        self.assertEqual(entry['name'], 'Maria Santos')
        self.assertEqual(entry['status'], 'Timed Out')
        self.assertNotEqual(entry['time_out'], '-')
        self.assertEqual(webapp_scanner.total_scans, 1)
        self.assertEqual(webapp_scanner.error_scans, 0)

        # Event popup assertions
        self.assertEqual(webapp_scanner.latest_timeout_event, {
            'status': 'success',
            'name': 'Maria Santos',
            'time_out': entry['time_out'],
            'id': '2023-10002'
        })

        # Firestore write assertion
        self.mock_doc_ref.update.assert_called_once_with({
            'time_out': entry['time_out'],
            'status': 'Timed Out'
        }, timeout=5.0)

    # -------------------------------------------------------------
    # 3. QR SCANNER: Already Timed Out Attendee (In-Memory)
    # -------------------------------------------------------------
    def test_qr_scan_already_timed_out_in_memory(self):
        """Attendee already timed out triggers 'already' event, error_scans increment, NO Firestore update."""
        original_timeout = '2026-10-07 10:15:00 AM'
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_003',
            'name': 'Pedro Penduko',
            'org': 'CpE',
            'user_id': '2023-10003',
            'email': 'pedro@test.com',
            'time_in': '2026-10-07 08:30:00 AM',
            'time_out': original_timeout,
            'status': 'Timed Out',
            'raw_data': 'REC_003'
        })

        self._simulate_single_qr_scan('REC_003')

        # State assertions
        entry = webapp_scanner.attendance_data[0]
        self.assertEqual(entry['status'], 'Timed Out')
        self.assertEqual(entry['time_out'], original_timeout)
        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 1)

        # Event popup assertions
        self.assertEqual(webapp_scanner.latest_timeout_event, {
            'status': 'already',
            'name': 'Pedro Penduko',
            'time_out': original_timeout,
            'id': '2023-10003'
        })

        # Firestore update must NOT be called
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 4. QR SCANNER: Already Timed Out Attendee (Firestore Lookup)
    # -------------------------------------------------------------
    def test_qr_scan_already_timed_out_firestore_lookup(self):
        """Attendee in Firestore with status Timed Out triggers 'already' event, error_scans increment."""
        original_timeout = '2026-10-07 11:00:00 AM'
        mock_doc = MagicMock()
        mock_doc.exists = True
        mock_doc.id = 'REC_FS_004'
        mock_doc.to_dict.return_value = {
            'first_name': 'Ana',
            'last_name': 'Reyes',
            'org': 'BSIT',
            'student_id': '2023-10004',
            'email': 'ana@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': original_timeout,
            'status': 'Timed Out'
        }
        self.mock_doc_ref.get.return_value = mock_doc

        self._simulate_single_qr_scan('REC_FS_004')

        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 1)
        self.assertEqual(webapp_scanner.latest_timeout_event, {
            'status': 'already',
            'name': 'Ana Reyes',
            'time_out': original_timeout,
            'id': '2023-10004'
        })
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 5. QR SCANNER: Unregistered Code (Not Found)
    # -------------------------------------------------------------
    def test_qr_scan_unregistered_code_not_found(self):
        """QR payload not matching memory and Firestore doc not existing triggers 'not_found' event."""
        mock_doc = MagicMock()
        mock_doc.exists = False
        self.mock_doc_ref.get.return_value = mock_doc

        self._simulate_single_qr_scan('NON_EXISTENT_QR_123')

        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 1)
        self.assertIsNotNone(webapp_scanner.latest_timeout_event)
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'not_found')
        self.assertEqual(webapp_scanner.latest_timeout_event['name'], 'Unregistered Code')
        self.assertEqual(webapp_scanner.latest_timeout_event['id'], 'NON_EXISTENT_QR_123'[:16])
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 6. QR SCANNER: Special Prefixes / Characters Skip Firestore
    # -------------------------------------------------------------
    def test_qr_scan_special_payload_does_not_query_firestore(self):
        """Payloads containing AUTH:, |, or ; bypass Firestore document lookup when not in memory."""
        self._simulate_single_qr_scan('AUTH:INVALID_KEY')

        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 1)
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'not_found')
        # doc.get() should NOT have been invoked
        self.mock_doc_ref.get.assert_not_called()
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 7. QR SCANNER: Short Payload Ignored
    # -------------------------------------------------------------
    def test_qr_scan_short_payload_ignored(self):
        """Payloads shorter than 4 characters are ignored entirely."""
        self._simulate_single_qr_scan('ABC')

        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertEqual(webapp_scanner.error_scans, 0)
        self.assertIsNone(webapp_scanner.latest_timeout_event)
        self.mock_doc_ref.get.assert_not_called()
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 8. MANUAL CHECKOUT API: Active Attendee in Memory
    # -------------------------------------------------------------
    def test_manual_checkout_in_memory_success(self):
        """Admin manual checkout for attendee in memory returns 200, updates status and Firestore."""
        webapp_scanner.attendance_data.append({
            'record_id': 'MAN_001',
            'name': 'Jose Rizal',
            'org': 'HIST',
            'user_id': '1896-0001',
            'email': 'rizal@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'raw_data': 'MAN_001'
        })

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'
            sess['admin_name'] = 'AdminTester'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'MAN_001'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data['success'])
        self.assertIn('Successfully timed out Jose Rizal', data['message'])

        # State assertions
        entry = webapp_scanner.attendance_data[0]
        self.assertEqual(entry['status'], 'Timed Out')
        self.assertNotEqual(entry['time_out'], '-')
        self.assertEqual(webapp_scanner.total_scans, 1)

        # Event popup assertion
        self.assertEqual(webapp_scanner.latest_timeout_event, {
            'status': 'success',
            'name': 'Jose Rizal',
            'time_out': entry['time_out'],
            'id': '1896-0001'
        })

        # Firestore write assertion
        self.mock_collection.document.assert_called_with('MAN_001')
        self.mock_doc_ref.update.assert_called_once_with({
            'time_out': entry['time_out'],
            'status': 'Timed Out'
        }, timeout=5.0)

    # -------------------------------------------------------------
    # 9. MANUAL CHECKOUT API: Match by Name (Case-Insensitive)
    # -------------------------------------------------------------
    def test_manual_checkout_match_by_name(self):
        """Manual checkout supports matching attendee name case-insensitively."""
        webapp_scanner.attendance_data.append({
            'record_id': 'MAN_002',
            'name': 'Andres Bonifacio',
            'org': 'HIST',
            'user_id': '1896-0002',
            'email': 'bonifacio@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'raw_data': 'MAN_002'
        })

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'andres bonifacio'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(webapp_scanner.attendance_data[0]['status'], 'Timed Out')
        self.assertEqual(webapp_scanner.total_scans, 1)
        self.mock_doc_ref.update.assert_called_once()

    # -------------------------------------------------------------
    # 10. MANUAL CHECKOUT API: Already Timed Out
    # -------------------------------------------------------------
    def test_manual_checkout_already_timed_out(self):
        """Manual checkout returns 400 when attendee has already timed out."""
        webapp_scanner.attendance_data.append({
            'record_id': 'MAN_003',
            'name': 'Apolinario Mabini',
            'org': 'HIST',
            'user_id': '1896-0003',
            'email': 'mabini@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '2026-10-07 10:00:00 AM',
            'status': 'Timed Out',
            'raw_data': 'MAN_003'
        })

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'MAN_003'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(data['success'])
        self.assertIn('already timed out', data['error'])
        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertIsNone(webapp_scanner.latest_timeout_event)
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 11. MANUAL CHECKOUT API: Attendee Not Found
    # -------------------------------------------------------------
    def test_manual_checkout_not_found(self):
        """Manual checkout returns 404 when attendee is neither in memory nor Firestore."""
        mock_doc = MagicMock()
        mock_doc.exists = False
        self.mock_doc_ref.get.return_value = mock_doc

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'UNKNOWN_TARGET'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 404)
        self.assertFalse(data['success'])
        self.assertIn('not found', data['error'])
        self.assertEqual(webapp_scanner.total_scans, 0)
        self.assertIsNone(webapp_scanner.latest_timeout_event)
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 12. MANUAL CHECKOUT API: Missing Target & Unauthorized
    # -------------------------------------------------------------
    def test_manual_checkout_validation_and_auth(self):
        """Validates empty target returns 400 and unauthenticated session returns 401."""
        # Unauthenticated request
        resp_unauth = self.client.post('/api/admin/manual_checkout', json={'target': 'MAN_001'})
        self.assertEqual(resp_unauth.status_code, 401)

        # Authenticated but empty target
        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp_empty = self.client.post('/api/admin/manual_checkout', json={'target': '   '})
        self.assertEqual(resp_empty.status_code, 400)
        self.assertIn('Attendee identifier is required', resp_empty.get_json()['error'])

    # -------------------------------------------------------------
    # 13. EDGE CASE: Manual Checkout with Short Target (< 4 chars)
    # -------------------------------------------------------------
    def test_manual_checkout_short_target(self):
        """Manual checkout allows targets shorter than 4 characters (e.g. '123' or 'ID1')."""
        webapp_scanner.attendance_data.append({
            'record_id': '123',
            'name': 'Short Target User',
            'org': 'TEST',
            'user_id': '123',
            'email': 'short@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'raw_data': '123'
        })

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': '123'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data['success'])
        self.assertEqual(webapp_scanner.attendance_data[0]['status'], 'Timed Out')
        self.assertEqual(webapp_scanner.total_scans, 1)
        self.mock_doc_ref.update.assert_called_once()

    # -------------------------------------------------------------
    # 14. EDGE CASE: Manual Target Containing '|' Exists in Firestore
    # -------------------------------------------------------------
    def test_manual_checkout_target_with_pipe_in_firestore(self):
        """Manual checkout queries Firestore even for targets containing '|' (unlike QR)."""
        mock_doc = MagicMock()
        mock_doc.exists = True
        mock_doc.id = 'DEPT|999'
        mock_doc.to_dict.return_value = {
            'first_name': 'Pipe',
            'last_name': 'User',
            'org': 'BSIT',
            'student_id': '2023-999',
            'email': 'pipe@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside'
        }
        self.mock_doc_ref.get.return_value = mock_doc

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'DEPT|999'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(data['success'])
        self.mock_collection.document.assert_called_with('DEPT|999')
        self.mock_doc_ref.get.assert_called_once()
        self.mock_doc_ref.update.assert_called_once()
        self.assertEqual(webapp_scanner.total_scans, 1)

    # -------------------------------------------------------------
    # 15. EDGE CASE: Manual Checkout with Status 'Timed Out' & time_out '-'
    # -------------------------------------------------------------
    def test_manual_checkout_status_timed_out_and_timeout_dash(self):
        """Manual checkout checks status == 'Timed Out' and rejects as already timed out even if time_out is '-'."""
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_CORRUPT_1',
            'name': 'Corrupt Record',
            'org': 'TEST',
            'user_id': 'CORRUPT-1',
            'email': 'c@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Timed Out',
            'raw_data': 'REC_CORRUPT_1'
        })

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'REC_CORRUPT_1'})
        data = resp.get_json()

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(data['success'])
        self.assertIn('already timed out', data['error'])
        self.assertEqual(webapp_scanner.total_scans, 0)
        self.mock_doc_ref.update.assert_not_called()

    # -------------------------------------------------------------
    # 16. EDGE CASE: QR Scan with Status 'Timed Out' & time_out '-'
    # -------------------------------------------------------------
    def test_qr_scan_status_timed_out_and_timeout_dash(self):
        """QR scanner succeeds if status == 'Inside' OR time_out == '-', so time_out == '-' allows checkout."""
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_CORRUPT_2',
            'name': 'Corrupt Record QR',
            'org': 'TEST',
            'user_id': 'CORRUPT-2',
            'email': 'c2@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Timed Out',
            'raw_data': 'REC_CORRUPT_2'
        })

        self._simulate_single_qr_scan('REC_CORRUPT_2')

        entry = webapp_scanner.attendance_data[0]
        self.assertNotEqual(entry['time_out'], '-')
        self.assertEqual(entry['status'], 'Timed Out')
        self.assertEqual(webapp_scanner.total_scans, 1)
        self.assertEqual(webapp_scanner.error_scans, 0)
        self.assertEqual(webapp_scanner.latest_timeout_event['status'], 'success')
        self.mock_doc_ref.update.assert_called_once()

    # -------------------------------------------------------------
    # 17. EDGE CASE: Manual Checkout Does Not Modify last_scan_message
    # -------------------------------------------------------------
    def test_manual_checkout_does_not_modify_last_scan_message(self):
        """Manual checkout leaves last_scan_message untouched (unlike QR scanner)."""
        webapp_scanner.attendance_data.append({
            'record_id': 'MAN_MSG_TEST',
            'name': 'Msg Preserved',
            'org': 'TEST',
            'user_id': 'MSG-1',
            'email': 'm@test.com',
            'time_in': '2026-10-07 08:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'raw_data': 'MAN_MSG_TEST'
        })
        webapp_scanner.last_scan_message = "INITIAL CAMERA BANNER"

        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.post('/api/admin/manual_checkout', json={'target': 'MAN_MSG_TEST'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(webapp_scanner.last_scan_message, "INITIAL CAMERA BANNER")

    # -------------------------------------------------------------
    # 18. CONCURRENCY: Simultaneous Timeouts on Same Attendee (200 Iterations)
    # -------------------------------------------------------------
    def _run_concurrency_stress_test(self, is_manual_1, is_manual_2, iterations=200):
        import threading
        for i in range(iterations):
            webapp_scanner.attendance_data.clear()
            webapp_scanner.total_scans = 0
            self.mock_doc_ref.reset_mock()

            rec_id = f'REC_RACE_{i}'
            webapp_scanner.attendance_data.append({
                'record_id': rec_id,
                'name': f'Concurrent User {i}',
                'org': 'BSIT',
                'user_id': f'2023-RACE-{i}',
                'email': 'race@test.com',
                'time_in': '2026-10-07 08:00:00 AM',
                'time_out': '-',
                'status': 'Inside',
                'raw_data': rec_id
            })

            barrier = threading.Barrier(2)
            results = []

            def worker(is_manual):
                try:
                    barrier.wait(timeout=2.0)
                    res = webapp_scanner.process_attendee_timeout(rec_id, is_manual=is_manual)
                    results.append(res[0])
                except Exception as e:
                    results.append(str(e))

            t1 = threading.Thread(target=worker, args=(is_manual_1,))
            t2 = threading.Thread(target=worker, args=(is_manual_2,))
            t1.start()
            t2.start()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

            self.assertEqual(webapp_scanner.total_scans, 1, f"Iteration {i} failed: total_scans != 1")
            self.assertEqual(self.mock_doc_ref.update.call_count, 1, f"Iteration {i} failed: update call_count != 1")
            self.assertCountEqual(results, ['success', 'already'], f"Iteration {i} failed: results != [success, already]")

    def test_concurrent_timeouts_mixed_mode(self):
        """200 iterations of simultaneous QR and manual checkout on same attendee."""
        self._run_concurrency_stress_test(is_manual_1=False, is_manual_2=True, iterations=200)

    def test_concurrent_timeouts_both_qr(self):
        """200 iterations of simultaneous QR scans on same attendee."""
        self._run_concurrency_stress_test(is_manual_1=False, is_manual_2=False, iterations=200)

    def test_concurrent_timeouts_both_manual(self):
        """200 iterations of simultaneous manual checkouts on same attendee."""
        self._run_concurrency_stress_test(is_manual_1=True, is_manual_2=True, iterations=200)


class TestDashboardRemovalAndAdminRoutes(unittest.TestCase):
    def setUp(self):
        self.client = webapp_scanner.app.test_client()
        webapp_scanner.attendance_data.clear()
        webapp_scanner.cooldown_tracker.clear()
        webapp_scanner.total_scans = 0
        webapp_scanner.error_scans = 0

    def test_root_redirects_to_admin(self):
        """GET / must redirect to /admin with 302."""
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers.get('Location', '').endswith('/admin'))

    def test_removed_purple_dashboard_routes_return_404(self):
        """Removed desktop routes must return 404."""
        self.assertEqual(self.client.get('/login').status_code, 404)
        self.assertEqual(self.client.post('/login').status_code, 404)
        self.assertEqual(self.client.get('/logout').status_code, 404)
        self.assertEqual(self.client.post('/super_admin/create_user').status_code, 404)
        self.assertEqual(self.client.post('/super_admin/clear_logs').status_code, 404)
        self.assertEqual(self.client.get('/api/status').status_code, 404)

    def test_admin_and_superadmin_pages_load_and_rbac(self):
        """Verify /admin login flow, role-based rendering, and unauthenticated redirects."""
        # Unauthenticated /admin -> 302 to /admin/login
        resp_unauth = self.client.get('/admin')
        self.assertEqual(resp_unauth.status_code, 302)
        self.assertTrue(resp_unauth.headers.get('Location', '').endswith('/admin/login'))

        # /admin/login loads with 200
        resp_login = self.client.get('/admin/login')
        self.assertEqual(resp_login.status_code, 200)

        # Authenticated as Admin
        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'
            sess['admin_name'] = 'Admin Staff'
        resp_admin = self.client.get('/admin')
        self.assertEqual(resp_admin.status_code, 200)
        self.assertIn(b'NU FAIRVIEW', resp_admin.data)
        self.assertIn(b'ADMIN', resp_admin.data)

        # Authenticated as Superadmin
        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'super_admin'
            sess['admin_name'] = 'Superadmin'
        resp_super = self.client.get('/admin')
        self.assertEqual(resp_super.status_code, 200)
        self.assertIn(b'SUPERADMIN', resp_super.data)
        self.assertIn(b'Superadmin Master Controls', resp_super.data)

    def test_csv_download_protected_and_exports_data(self):
        """GET /download requires admin authentication, excludes internal columns, and neutralizes formula injection."""
        # Unauthenticated -> redirect to /admin/login
        resp_unauth = self.client.get('/download')
        self.assertEqual(resp_unauth.status_code, 302)
        self.assertTrue(resp_unauth.headers.get('Location', '').endswith('/admin/login'))

        # Seed attendance records:
        # Record 1: Inside attendee with exact '-' time_out (must NOT be modified)
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_INTERNAL_001',
            'time_in': '2026-10-09 10:00:00 AM',
            'time_out': '-',
            'status': 'Inside',
            'name': 'Standard Attendee',
            'org': 'BSCS',
            'user_id': '2024-CSV-01',
            'email': 'attendee@example.com',
            'raw_data': 'SECRET_RAW_PAYLOAD_001'
        })
        # Record 2: Attendee whose name starts with '-' followed by text (MUST be prefixed)
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_INTERNAL_002',
            'time_in': '2026-10-09 10:05:00 AM',
            'time_out': '2026-10-09 11:00:00 AM',
            'status': 'Timed Out',
            'name': '-De la Cruz',
            'org': 'BSIT',
            'user_id': '2024-CSV-02',
            'email': 'delacruz@example.com',
            'raw_data': 'SECRET_RAW_PAYLOAD_002'
        })
        # Record 3: Formula injection payloads (=, +, @, \t, \r)
        webapp_scanner.attendance_data.append({
            'record_id': 'REC_INTERNAL_003',
            'time_in': '2026-10-09 10:10:00 AM',
            'time_out': '2026-10-09 11:30:00 AM',
            'status': 'Timed Out',
            'name': '=CMD(calc)',
            'org': '+SPECIAL_ORG',
            'user_id': '\tTAB_ID',
            'email': '\rCR_EMAIL@test.com',
            'raw_data': 'SECRET_RAW_PAYLOAD_003'
        })

        # Authenticated as admin
        with self.client.session_transaction() as sess:
            sess['admin_role'] = 'admin'

        resp = self.client.get('/download')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.headers.get('Content-Type', '').startswith('text/csv'))
        content = resp.data.decode('utf-8')

        # 1. Assert exact headers: record_id and raw_data MUST NOT be present
        import io
        import csv
        reader = list(csv.reader(io.StringIO(content)))
        self.assertEqual(reader[0], ['time_in', 'time_out', 'status', 'name', 'org', 'user_id', 'email'])
        self.assertNotIn('record_id', reader[0])
        self.assertNotIn('raw_data', reader[0])
        self.assertNotIn('REC_INTERNAL_001', content)
        self.assertNotIn('SECRET_RAW_PAYLOAD_001', content)

        # 2. Inside attendee's time_out cell MUST be exactly "-"
        self.assertEqual(reader[1][1], '-')
        self.assertNotEqual(reader[1][1], "'-")

        # 3. Name starting with "-" followed by text MUST be prefixed with single quote
        self.assertEqual(reader[2][3], "'-De la Cruz")
        self.assertIn("'-De la Cruz", content)

        # 4. Formula injection characters (=, +, \t, \r) MUST be prefixed with single quote
        self.assertEqual(reader[3][3], "'=CMD(calc)")
        self.assertEqual(reader[3][4], "'+SPECIAL_ORG")
        self.assertEqual(reader[3][5], "'\tTAB_ID")
        self.assertEqual(reader[3][6], "'\rCR_EMAIL@test.com")
        self.assertIn("'=CMD(calc)", content)
        self.assertIn("'+SPECIAL_ORG", content)
        self.assertIn("'\tTAB_ID", content)
        self.assertIn("'\rCR_EMAIL@test.com", content)

        # Confirm un-neutralized formula cells do not appear as raw values
        self.assertNotIn(',=CMD(calc)', content)
        self.assertNotIn(',+SPECIAL_ORG', content)
        self.assertNotIn(',\tTAB_ID', content)
        self.assertNotIn(',\rCR_EMAIL@test.com', content)

    def test_default_pin_startup_warning(self):
        """_warn_if_default_pins emits warning when PINs are unset, and remains silent when PINs are set."""
        import os
        import io
        from unittest.mock import patch

        # 1. Environment cleared: warning MUST appear
        captured_missing = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch('sys.stdout', captured_missing):
            warned = webapp_scanner._warn_if_default_pins()
            self.assertTrue(warned)

        output_missing = captured_missing.getvalue()
        self.assertIn("Default PINs are in use", output_missing)
        self.assertIn("ADMIN_PIN or SUPERADMIN_PIN not set", output_missing)

        # 2. Both PINs set in environment: warning MUST NOT appear
        captured_set = io.StringIO()
        custom_env = {'ADMIN_PIN': 'env_admin_123', 'SUPERADMIN_PIN': 'env_super_456'}
        with patch.dict(os.environ, custom_env, clear=True), patch('sys.stdout', captured_set):
            warned = webapp_scanner._warn_if_default_pins()
            self.assertFalse(warned)

        output_set = captured_set.getvalue()
        self.assertNotIn("Default PINs are in use", output_set)
        self.assertEqual(output_set, "")


if __name__ == '__main__':
    unittest.main()

