"""Long histories must not add a new group of SQL lookups per meeting."""
import unittest

import booking
import run_load
import test_server


class HistoryScalingTest(unittest.TestCase):
    setUp = test_server.WorkflowTest.setUp
    tearDown = test_server.WorkflowTest.tearDown
    request = test_server.WorkflowTest.request

    def test_history_queries_remain_bounded_and_private_fields_stay_private(self):
        import server
        # The test's own database is disposable; remove only its already-created settings.
        with server.connection() as db:
            db.execute('DELETE FROM settings')
        run_load.seed(server.DB,8,4,80,0)
        for role,actor in [('client','client0'),('psychologist','psy0'),('admin',None)]:
            queries=[]
            with server.connection() as db:
                db.set_trace_callback(queries.append)
                items=booking.listings(db,role,actor)
            self.assertGreater(len(items),10)
            self.assertLessEqual(len(queries),12,f'{role}: {len(queries)} queries for {len(items)} meetings')
            for item in items:
                self.assertNotIn('request_key',item)
                self.assertNotIn('client_id',item)
                self.assertNotIn('salt',item)
                self.assertEqual(item['outcome']['state'],'unreported')
                self.assertIsNone(item['change'])
                self.assertEqual(item['history'],[])
                if role=='client':self.assertEqual(item['psychologist_approach'],'КПТ')


if __name__=='__main__':
    unittest.main()
