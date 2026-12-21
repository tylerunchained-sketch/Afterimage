from contextlib import closing
from unittest.mock import patch

from afterimage import library as lib, reader, roster
from .test_storage import SyntheticLibrary


class RosterTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.one = self.add()
        self.scope = reader.Scope("甲", 1)

    def record_names(self, mid, lines, kind="text", state="done"):
        self.db.execute("""UPDATE jobs SET state='running',revision=revision+1
                        WHERE media=? AND layer='subtitles'""", (mid,))
        job = dict(self.db.execute("SELECT * FROM jobs WHERE media=? AND layer='subtitles'", (mid,)).fetchone())
        item = {**job, **lib.medium(self.db, mid), "job": job["id"]}
        lib.begin_run(self.db, item, {"kind": kind})
        for n, (start, text) in enumerate(lines):
            lib.record(self.db, item, n, start, start+.5, text, {"raw": text})
        lib.finish(self.db, item, state)

    def test_count_once_per_interval_and_freeze_at_completion(self):
        self.record_names(self.one, [(0, "小枫！小枫！"), (0, "小枫！"), (1, "小枫，等等"),
                                     (2, "小雪：你好"), (3, "小雪和小枫")])
        names = [("小枫", 3), ("小雪", 2)]
        self.assertEqual(roster.candidates(self.db, self.scope), names)
        with patch.object(roster, "extract", side_effect=AssertionError), patch.object(
                roster, "_rank", side_effect=AssertionError):
            self.record_names(self.one, [(0, "小山"), (1, "小山")])
            with closing(lib.connect(self.home)) as db:
                roster.ensure(db, self.scope)
                self.assertEqual(roster.candidates(db, self.scope), names)

    def test_missing_partial_legacy_and_manual_edits_after_restart(self):
        self.assertFalse(roster.candidates(self.db, self.scope))
        lines = [(0, "小枫"), (1, "小枫")]
        self.record_names(self.one, lines, state="failed")
        roster.ensure(self.db, self.scope)
        self.assertFalse(roster.candidates(self.db, self.scope))
        self.record_names(self.one, lines, kind="asr")
        self.assertFalse(roster.candidates(self.db, self.scope))
        with patch.object(roster, "seed"):
            self.record_names(self.one, lines)
        roster.ensure(self.db, self.scope)
        self.assertEqual(roster.candidates(self.db, self.scope), [("小枫", 2)])
        roster.edit(self.db, self.scope, "小枫", False)
        roster.edit(self.db, self.scope, "鹿", True)
        with closing(lib.connect(self.home)) as db:
            self.assertEqual(roster.candidates(db, self.scope), [("鹿", 0)])
            roster.edit(db, self.scope, "小枫", True)
            self.assertEqual(roster.candidates(db, self.scope), [("小枫", 2), ("鹿", 0)])

    def test_no_future_names_counts_or_hints_before_boundary(self):
        self.record_names(self.one, [(0, "小枫"), (1, "小枫"), (2, "小雪"), (3, "小雪")])
        self.record_names(self.add(ep=2), [(0, "小枫"), (1, "小雪")])
        early = reader.Scope("甲", 1, 3.49)
        later = reader.Scope("甲", 2)
        self.assertEqual(dict(roster.candidates(self.db, later)), {"小枫": 3, "小雪": 3})
        roster.edit(self.db, later, "小枫", False)
        roster.edit(self.db, later, "晚出现", True)
        self.assertEqual(roster.candidates(self.db, early), [("小枫", 2)])
        self.assertEqual(roster.candidates(self.db, later), [("小雪", 3), ("晚出现", 0)])
        self.assertFalse(roster.candidates(self.db, reader.Scope("乙", 2)))

    def test_bilingual_names_and_common_phrases(self):
        self.record_names(self.one, [(0, "希！\n希さん！"), (1, "希\n希は？"), (2, "希望\n希望だ"),
                                     (2.5, "如果"), (3, "如果"), (3.5, "如果")])
        self.assertEqual(roster.candidates(self.db, self.scope), [("希", 2)])
