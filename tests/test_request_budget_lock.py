"""A failed cross-process budget lock must prevent the next request."""
import unittest
from types import SimpleNamespace
from unittest import mock

from stealthprint import survey


class BudgetLockTests(unittest.TestCase):
    def test_lock_errors_do_not_reserve_or_send_requests(self):
        for error in (OSError("unsupported"), PermissionError("denied"), BlockingIOError("busy")):
            with self.subTest(error=error):
                path = "/synthetic/request-budget"
                lock_api = SimpleNamespace(LOCK_EX=2, flock=mock.Mock(side_effect=error))
                files = mock.mock_open(read_data="2")
                send = mock.Mock()
                with mock.patch.object(survey, "fcntl", lock_api), \
                        mock.patch.object(survey, "open", files, create=True), \
                        mock.patch.object(survey.os.path, "exists", return_value=True), \
                        mock.patch.object(survey.os, "replace") as replace:
                    budget = survey.RequestBudget(5, path)
                    with self.assertRaisesRegex(survey.BudgetExhausted, "cannot lock shared request budget"):
                        budget.take()
                        send()
                    self.assertEqual(budget.spent, 2)
                    lock_api.flock.assert_called_once()
                    self.assertEqual(files.call_args_list, [
                        mock.call(path, encoding="utf-8"),
                        mock.call(path + ".lock", "a"),
                    ])
                    files().write.assert_not_called()
                    replace.assert_not_called()
                    send.assert_not_called()

    def test_recovered_lock_can_reserve_the_next_request(self):
        path = "/synthetic/request-budget"
        lock_api = SimpleNamespace(LOCK_EX=2, flock=mock.Mock(side_effect=[OSError("temporary"), None, None]))
        files = mock.mock_open(read_data="2")
        with mock.patch.object(survey, "fcntl", lock_api), \
                mock.patch.object(survey, "open", files, create=True), \
                mock.patch.object(survey.os.path, "exists", return_value=True), \
                mock.patch.object(survey.os, "replace") as replace:
            budget = survey.RequestBudget(3, path)
            with self.assertRaises(survey.BudgetExhausted):
                budget.take()
            self.assertEqual(budget.spent, 2)
            budget.take()
            self.assertEqual(budget.spent, 3)
            files().write.assert_called_once_with("3")
            replace.assert_called_once_with(path + ".tmp", path)
            with self.assertRaises(survey.BudgetExhausted):
                budget.take()
            replace.assert_called_once()


if __name__ == "__main__":
    unittest.main()
