import unittest
from unittest.mock import Mock, patch

from . import insight_analysis as rules


def make_note(index):
    return {'id': str(index), 'content': '记录一个问题' * 5, 'tag': '工作', 'created_at': '2026-12-01'}


def report(source_id):
    return {
        'title': '观察', 'summary': '这里有一条观察',
        'findings': [{'title': '问题', 'detail': '可以继续回顾', 'source_ids': [source_id]}],
        'next_step': '选择一条记录再思考',
    }


class InsightAnalysisTests(unittest.TestCase):
    def test_batches_cover_all_rows_and_reject_excess(self):
        notes = [make_note(index) for index in range(6)]
        with patch.multiple(rules, BATCH_BYTES=400, MAX_BATCHES=3):
            batches = rules.partition(notes)
            self.assertEqual([note for batch in batches for note in batch], notes)
            self.assertGreater(len(batches), 1)
            with self.assertRaisesRegex(ValueError, '超出本次洞察预算'):
                rules.partition(notes * 3)

    def test_rejects_one_over_budget_note(self):
        with patch.object(rules, 'BATCH_BYTES', 10):
            with self.assertRaisesRegex(ValueError, '单条闪念'):
                rules.partition([make_note(1)])

    def test_multibatch_checks_provenance_and_reports_complete_progress(self):
        batches = [[make_note(1), make_note(2)], [make_note(3)]]
        ask = Mock(side_effect=[
            rules.encode({'summary': '第一批', 'source_ids': ['1']}),
            rules.encode({'summary': '第二批', 'source_ids': ['3']}),
            rules.encode(report('3')),
        ])
        progress = Mock()
        self.assertEqual(rules.analyze('themes', batches, ask, progress), report('3'))
        self.assertEqual([call.args[0] for call in progress.call_args_list], [2, 3])
        self.assertNotIn(batches[0][0]['content'], ask.call_args_list[-1].args[0])

    def test_invalid_citation_fails_without_a_report(self):
        with self.assertRaisesRegex(ValueError, '引用无法验证'):
            rules.analyze('themes', [[make_note(1)]], Mock(return_value=rules.encode(report('2'))), Mock())

    def test_failed_batch_does_not_produce_partial_report(self):
        ask = Mock(side_effect=[rules.encode({'summary': '第一批', 'source_ids': ['1']}), TimeoutError()])
        with self.assertRaises(TimeoutError):
            rules.analyze('themes', [[make_note(1)], [make_note(2)]], ask, Mock())
        self.assertEqual(ask.call_count, 2)
