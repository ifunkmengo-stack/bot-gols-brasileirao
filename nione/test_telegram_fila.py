import unittest

from telegram_fila import EditRetries, order


class EditTests(unittest.TestCase):
    def test_retry_wakes_when_idle_and_isolated_by_message(self):
        queue = EditRetries()
        queue.defer(401, 100)
        self.assertFalse(queue.due(104))
        self.assertTrue(queue.due(105))
        self.assertTrue(queue.ready(402, 103))
        self.assertFalse(queue.ready(401, 103))
        queue.defer(401, 105)
        self.assertFalse(queue.due(114))
        for now in range(200, 801, 100):
            queue.defer(401, now)
        self.assertTrue(queue.ready(401, 860))
        queue.defer(401, 900, 120)
        self.assertFalse(queue.ready(401, 1019))
        queue.forget(401)
        self.assertFalse(queue.due(1500))

    def test_new_goals_and_alerts_before_old_edits(self):
        goals = [dict(msg=400, id=1),dict(msg=None,id=3),dict(msg=None,id=5)]
        alerts = [dict(msg=405,id=2,kind='red'),dict(msg=None,id=4,kind='red'),
                  dict(msg=None,id=6,kind='penalty')]
        self.assertEqual([r['id'] for r in order(goals,alerts)], [6,3,5,4,1,2])

    def test_expired_selection_is_removed(self):
        retries = EditRetries()
        retries.defer(42, 1)
        retries.retain({11, 21})
        self.assertFalse(retries.due(100))
