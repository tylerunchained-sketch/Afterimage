"""End-to-end synthetic tests for the scoped gallery, rechecks and motion cache."""
import json
import sys
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from afterimage import annotations as user, portrait_index as index
from afterimage import portrait_links, portrait_match, portraits, reader
from afterimage.__main__ import execute, parser
from .test_portraits import Fake
from .test_storage import SyntheticLibrary


HEAD = (.2, .2, .4, .4)
OTHER = (.62, .1, .82, .3)
BODY = (.15, .19, .45, .95)


def region(score=1., box=HEAD, dim=128, axis=1):
    v = np.zeros(dim)
    v[0], v[axis] = score, np.sqrt(1-score**2)
    return box, .96, v


def body(score=1., box=BODY):
    return region(score, box, 768)


class SearchTests(SyntheticLibrary):
    def setUp(self):
        super().setUp()
        self.one = self.add()
        self.two = self.add(ep=2)
        self.record(self.one, "red", "orange", "purple")
        self.record(self.two, "black", "brown", "yellow")
        self.early = reader.Scope("甲", 1)
        self.scope = reader.Scope("甲", 2)
        self.refs = [r["ref"] for r in reader.query(self.db, self.scope)["items"]]

    def build(self, heads, bodies=None, **options):
        load = (lambda: Fake(bodies)) if bodies is not None else None
        return index.build(self.db, self.scope, "live", lambda: Fake(heads), body_load=load, **options)

    def mark(self, at=0., episode=1, **kw):
        return user.mark(self.db, self.early if episode == 1 else self.scope,
                         self.refs[episode-1], "鹿", at, .3, .3, **kw)

    def find(self, scope=None, **opts):
        return portraits.find(self.db, scope or self.scope, name="鹿", all_frames=True, **opts)

    def cli(self, cmd, *args, through="2"):
        return execute(parser().parse_args(
            ["--home", str(self.home), cmd, "--title", "甲", "--through", through, *args]))

    def test_reference_angles_never_average_away_or_depend_on_insertion_order(self):
        self.build([[region()], [region(0.)], [], [region(.37, axis=2)], [region(0.)], []])
        self.mark()
        self.assertEqual(self.find(episodes=[2])["items"][0]["similarity"], .37)
        self.mark(1)
        result = self.find(episodes=[2])
        self.assertEqual([x["similarity"] for x in result["items"]], [1., .37])
        self.assertEqual(result["reference_use"]["head"], 2)
        self.assertTrue(result["reference_use"]["check_angles"])
        self.assertEqual(result["items"][0]["strength"], "strong")
        marks = index.references(self.db, self.scope)
        with patch.object(index, "references", return_value=dict(reversed(list(marks.items())))):
            self.assertEqual(result, self.find(episodes=[2]))

    def test_negative_feedback_is_named_scoped_reversible_and_not_a_new_identity(self):
        self.build([[region()], [region(.52)], [region(.54)], [region(.53)], [region(.95)], []])
        self.mark()
        old = self.find(self.early)
        before = self.find()
        review = self.find(self.early, suggest=True)
        args = (self.refs[0], "--name", "鹿", "--pick", "2", "--point", ".3", ".3")
        mark = self.cli("mark", *args, "--exclude")
        self.assertTrue(mark["excluded"])
        self.assertEqual(self.cli("cast", "--excluded", through="1"), {})
        self.assertEqual(self.cli("cast", "--excluded")["鹿"][0]["key"], mark["key"])
        self.assertEqual(len(self.cli("cast")["鹿"]), 1)
        self.assertEqual(self.find(self.early), old)
        self.assertEqual(self.find(self.early, suggest=True), review)
        self.assertEqual([(h["episode"], h["pick"]) for h in self.find()["items"]], [(2, 2)])
        self.assertFalse(self.find(leads=True)["items"])
        self.assertEqual(self.find()["references"], 1)
        self.cli("unmark", self.refs[0], mark["key"])
        self.assertEqual(self.find(), before)

    def test_explicit_exclusion_does_not_discard_a_different_position_in_the_frame(self):
        self.build([[region()], [], [], [region(.14), region(.8, OTHER)], [], []])
        self.mark()
        self.mark(episode=2, exclude=True)
        item, = self.find()["items"]
        self.assertEqual(item["point"], [.72, .2])
        self.assertFalse(portraits.find(self.db, self.scope, name="牛")["items"])

    def test_explicit_feedback_removes_the_winner_and_runner_up_from_competition(self):
        self.build([[region()], [], [], [region(.85), region(.7, OTHER, axis=2)],
                    [region(.78), region(.8, OTHER, axis=2)], []])
        self.mark()
        wrong, = self.find()["items"]
        self.assertEqual(wrong["point"], [.3, .3])
        exclusion = self.mark(episode=2, exclude=True)
        other = user.mark(self.db, self.scope, self.refs[1], "牛", 1., .3, .3)
        hits = self.find()["items"]
        self.assertEqual([h["pick"] for h in hits], [2, 1])
        self.assertTrue(all(h["point"] == [.72, .2] for h in hits))
        user.withdraw(self.db, self.scope, self.refs[1], exclusion["key"])
        self.assertEqual([x["pick"] for x in self.find()["items"]], [2])
        user.withdraw(self.db, self.scope, self.refs[1], other["key"])
        self.assertEqual(self.find()["items"], [wrong])

    def test_overlapping_exclusion_blocks_the_point_without_teaching_two_negatives(self):
        self.build([[region()], [], [], [region(.82), region(.51, (.28, .28, .53, .53))],
                    [region(.82)], []])
        self.mark()
        self.mark(episode=2, exclude=True)
        self.assertEqual([item["pick"] for item in self.find()["items"]], [2])

    def test_conflicting_exact_point_supplies_no_reference(self):
        self.build([[region()]]*6)
        self.mark()
        mark = self.mark(exclude=True)
        self.assertEqual(self.find()["reference_use"]["unused"], 1)
        self.assertFalse(self.find(suggest=True)["items"])
        user.withdraw(self.db, self.scope, self.refs[0], mark["key"])
        self.assertEqual(self.find()["references"], 1)

    def test_guided_review_surfaces_close_calls_without_promoting_them(self):
        self.build([[region()], [region(0.)], [], [region(.71)], [region(.99)], []])
        self.mark()
        user.mark(self.db, self.early, self.refs[0], "牛", 1., .3, .3)
        before = list(self.db.iterdump())
        easy, = self.find(episodes=[2])["items"]
        self.assertEqual(easy["pick"], 2)
        extra, = self.find(episodes=[2], suggest=True)["items"]
        self.assertEqual((extra["pick"], extra["priority"]), (1, "conflict"))
        self.assertIn("另一个", extra["reason"])
        self.assertEqual(list(self.db.iterdump()), before)
        self.assertFalse(self.find(self.early, suggest=True)["items"])
        self.mark(episode=2, exclude=True)
        self.assertFalse(self.find(episodes=[2], suggest=True)["items"])

    def test_close_locations_and_distinct_reference_counts(self):
        self.build([[region()], [region(.99)], [region(.52)], [region(.42), region(.41, OTHER)], [], []])
        self.mark()
        self.mark(1)
        page = self.find(suggest=True)
        self.assertEqual((page["reference_use"]["head"], page["reference_use"]["groups"]), (2, 1))
        question, = page["items"]
        self.assertEqual(question["priority"], "conflict")
        self.assertIn("两处", question["reason"])
        self.mark(2)
        self.assertEqual(self.find(suggest=True)["reference_use"]["groups"], 2)

    def test_suggestion_counts_other_records_not_nearly_identical_frames(self):
        self.build([[region()], [region(.34)], [region(.99, axis=2)],
                    [region(.22)], [region(.21)], [region(.23)]])
        self.mark()
        before = list(self.db.iterdump())
        page = self.cli("portraits", "--name", "鹿", "--suggest", "--limit", "1")
        hit, = page["items"]
        self.assertEqual((hit["pick"], hit["gain"], hit["status"]), (2, 1, "suggestion"))
        self.assertEqual(list(self.db.iterdump()), before)
        self.assertEqual(self.find(episodes=[1], suggest=True)["items"][0]["gain"], 0)
        self.assertEqual(self.find(self.early, suggest=True), self.find(self.early, suggest=True))
        self.assertEqual(self.find(episodes=[2])["items"], [])
        self.mark(1)
        self.assertEqual(len(self.find(episodes=[2])["items"]), 3)
        self.assertEqual(self.find()["references"], 2)
        for kw in ({"suggest": True}, {"leads": True}, {"name": "鹿", "leads": True, "wider": True}):
            with self.assertRaises(ValueError):
                portraits.find(self.db, self.scope, **kw)

    def test_supplementary_body_is_separate_and_never_overrides_a_changed_outfit(self):
        report = self.build([[region()], [], [], [region(.33)], [region(.85)], []],
                            [[body()], [], [], [body(.75)], [body(.1)], [body(.8)]])
        self.assertEqual(report["body"]["indexed"], 6)
        self.mark()
        baseline = self.find(episodes=[2])
        self.assertEqual([item["pick"] for item in baseline["items"]], [2, 1])
        self.assertEqual(baseline["items"][1]["appearance"], .75)
        self.assertEqual(baseline["references"], 1)
        lead, = self.find(leads=True)["items"]
        self.assertEqual((lead["kind"], lead["status"]), ("live-body", "appearance"))
        self.assertEqual(lead["point"], [.3, .57])
        self.mark(2, episode=2)
        self.assertEqual(self.find()["reference_use"], {"head": 1, "body_only": 1, "unused": 0})
        self.assertFalse(self.find(leads=True)["items"])

    def test_two_heads_one_body_and_negative_body_do_not_create_a_false_match(self):
        self.build([[region(), region(.1, OTHER)], [], [], [region(.33)], [], []],
                   [[body(box=(.1, .05, .95, 1.))], [], [], [body(.9)], [], []])
        self.mark()
        self.assertFalse(self.find()["items"])
        hit, = self.find(leads=True)["items"]
        self.assertEqual(hit["status"], "weak")
        user.mark(self.db, self.scope, self.refs[1], "鹿", 0., .3, .7, exclude=True)
        self.assertFalse(self.find(leads=True)["items"])

    def test_click_below_two_heads_never_teaches_a_shared_body(self):
        wide = (.1, .05, .95, 1.)
        self.build([[region(), region(.1, OTHER)], [], [], [], [], []],
                   [[body(box=wide)], [], [], [body(.98)], [], []])
        user.mark(self.db, self.early, self.refs[0], "鹿", 0., .3, .7)
        self.assertEqual(self.find()["reference_use"]["unused"], 1)
        self.assertFalse(self.find(leads=True)["items"])
        self.assertFalse(self.find(suggest=True)["items"])

    def test_one_clothing_reference_can_prompt_a_face_question_but_cannot_label_it(self):
        self.build([[], [], [], [region()], [region(.92)], []],
                   [[body()], [], [], [body(.85)], [], []])
        user.mark(self.db, self.early, self.refs[0], "鹿", 0., .3, .7)
        before = self.find()
        self.assertEqual(before["items"], [])
        question, = self.find(suggest=True)["items"]
        self.assertEqual((question["kind"], question["point"], question["appearance"]),
                         ("live", [.3, .3], .85))
        self.assertNotIn("similarity", question)
        self.assertEqual(self.find(), before)
        self.mark(episode=2)
        self.assertEqual([x["pick"] for x in self.find()["items"]], [2])

    def test_supplementary_pass_reuses_the_first_pass_after_interruption(self):
        with self.assertRaises(StopIteration):
            self.build([[region()]]*6, [[body()]])
        self.assertEqual(self.find()["indexed"], 6)
        got = self.build([], [[body()]]*6)
        self.assertEqual((got["reused"], got["body"]["indexed"]), (6, 6))
        with self.assertRaises(ValueError):
            self.cli("index-portraits", "--kind", "live", "--device", "cpu", "--detector", "a",
                     "--encoder", "b", "--body-encoder", "d")
        self.assertEqual(self.build([], [])["body"]["reused"], 6)

    def test_body_damage_is_reported_and_rebuilding_does_not_reload_heads(self):
        self.build([[region()]]*6, [[body()]]*6)
        self.db.execute("UPDATE portrait_cache SET data=x'ffff' WHERE profile=? AND at=1",
                        (index.BODIES["live-body"][0],))
        self.assertEqual(self.find()["damaged"], 2)
        out = self.build([], [[body()]]*2)
        self.assertEqual(out["body"]["indexed"], 2)
        self.assertEqual(self.find()["damaged"], 0)

    def motion(self, value=([(0, 0, .8)], []), *, kind="live", sequence=None):
        cv = Mock()
        cv.imdecode.return_value = np.zeros((64, 64, 3), np.uint8)
        with patch.dict(sys.modules, {"cv2": cv}), patch(
                "afterimage.portrait_motion.evidence", return_value=value, side_effect=sequence):
            return index.build(self.db, self.scope, kind, lambda: Fake([]), motion=True)["motion"]

    def test_concurrent_review_cannot_scatter_the_original_motion_sequence(self):
        self.build([[region()]] + [[region(.1)]] * 5)
        self.mark()
        parent = reader._ref(self.refs[0])[0]
        review = "a" * 24
        self.db.execute("""INSERT INTO runs(version,media,layer,provenance,created,parent,lo,hi,complete)
                         VALUES(?,?,'visual','{}',9999999999,?,0,4,1)""", (review, self.one, parent))
        self.db.execute("""INSERT INTO jobs(media,layer,parent,version,state)
                         VALUES(?,'visual',?,?,'done')""", (self.one, parent, review))
        self.db.execute("INSERT INTO notes VALUES(?,0,0,4,'加密','{}')", (review,))
        self.db.execute("INSERT INTO frames SELECT ?,n,at+.25,file FROM frames WHERE version=?", (review, parent))
        self.assertEqual(self.build([[region(.12)]]*3)["indexed"], 3)
        self.assertEqual(self.motion()["indexed"], 6)
        result = self.find()
        self.assertEqual([h["pick"] for h in result["items"]], [2, 3])
        self.assertTrue(all(h["ref"] == self.refs[0] for h in result["items"]))
        self.assertEqual(self.motion()["reused"], 6)

    def test_motion_is_bidirectional_anchored_and_never_crosses_a_cut_or_range(self):
        self.build([[region(.1)], [region()], [region(.14)], [region(.2)], [region(.1)], [region(.2)]])
        self.mark(1)
        self.assertEqual(self.motion()["indexed"], 4)
        self.assertEqual(self.motion()["reused"], 4)
        result = self.find()
        self.assertEqual([h["pick"] for h in result["items"]], [1, 3])
        for hit in result["items"]:
            self.assertEqual(hit["status"], "continuity")
            self.assertEqual(hit["anchor"]["at"], 1.)
            self.assertNotIn("similarity", hit)
        self.assertFalse(self.find(start=2.)["items"])
        self.assertFalse(self.find(end=1.)["items"])
        self.assertFalse(self.find(reader.Scope("甲", 1, 3.99))["items"])
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (json.dumps({"cuts": [1.5]}), reader._ref(self.refs[0])[0]))
        self.assertEqual([h["pick"] for h in self.find()["items"]], [1])
        self.mark(0, exclude=True)
        self.assertFalse(self.find()["items"])

    def test_projection_is_a_hint_only_and_never_anchors_the_next_frame(self):
        self.build([[region()], [], [], [], [], []])
        self.mark()
        self.motion(([], [[1, 0, list(HEAD), .8]]))
        self.assertFalse(self.find()["items"])
        hit, = self.find(leads=True)["items"]
        self.assertTrue(hit["projected"])
        self.assertEqual(hit["pick"], 2)
        self.assertEqual(self.find(suggest=True)["items"], [])

    def test_motion_does_not_hide_a_direct_weak_hit_in_wider_search(self):
        self.build([[region()], [region(.33)], [region(.02)], [], [], []])
        self.mark()
        self.motion(([(0, 0, .35)], []))
        weak, = self.find(wider=True)["items"]
        self.assertEqual((weak["status"], weak["similarity"], weak["anchor"]["pick"]), ("weak", .33, 1))
        self.assertFalse(self.find()["items"])
        self.assertIn(weak, self.find(leads=True)["items"])

    def test_motion_cache_rejects_ambiguous_projections_and_non_numeric_values(self):
        frame = {"ref": "r", "at": 1., "file": "one", "cuts": "[]"}
        other = {**frame, "at": 2.}
        regions = np.array([HEAD])
        key = portrait_links._key(frame, other, regions, regions)
        self.assertFalse(portrait_links.adjacent(frame, {**other, "cuts": "[false]"}))
        for pair, projection in (([[0, 0, True]], []), ([[0, 0, .8]], [[1, 0, HEAD, .6]]),
                                 ([], [[1, 0, [False, 0., .5, 1.], .8]])):
            self.assertIsNone(portrait_links.unpack(json.dumps([key, [pair, projection]]),
                                                   frame, other, regions, regions))

    def test_inconsistent_or_invalid_motion_cache_fails_closed(self):
        self.build([[region()], [region(.05)], [region(.15)], [region(.05)], [region(.05)], [region(.05)]])
        self.mark()
        self.motion()
        where = (portrait_links.profile("live"), reader._ref(self.refs[0])[0])
        self.assertEqual(len(self.find()["items"]), 2)
        self.db.execute("UPDATE portrait_cache SET data=x'ff' WHERE profile=? AND version=? AND at=1", where)
        self.assertEqual(self.find()["damaged"], 1)
        self.assertFalse(self.find()["items"])
        self.assertEqual(self.motion()["indexed"], 1)
        self.db.execute("UPDATE frames SET file='other' WHERE version=? AND at=0", where[1:])
        self.assertFalse(self.find()["items"])

    def test_profile_dimensions_match_cache_contract(self):
        self.assertEqual(set(index.PROFILES) | set(index.BODIES), set(portrait_match.LEVELS))
        for _, dim in (*index.PROFILES.values(), *index.BODIES.values()):
            self.assertEqual(index.unpack(index.pack([region(dim=dim)], dim), dim).shape, (1, dim+5))

    def test_second_profile_can_be_partially_built_without_hiding_first_profile(self):
        self.build([[region()], [], [], [region(.75)], [], []])
        self.mark()
        index.build(self.db, self.scope, "live-arc", lambda: Fake([[region(dim=512)], [], []]), episodes=[2])
        hit, = self.find()["items"]
        self.assertEqual(hit["kind"], "live")
        index.build(self.db, self.early, "live-arc", lambda: Fake([[region(dim=512)], [], []]))
        hit, = self.find()["items"]
        self.assertEqual(hit["kind"], "live-arc")
        self.assertEqual(self.find(kind="live")["items"][0]["kind"], "live")
        self.assertEqual(self.find()["references"], 1)

    def test_partial_face_upgrade_keeps_an_independent_body_reference_exactly_once(self):
        torso = (.15, .28, .45, .95)
        self.build([[region()], [region()], [], [], [], []],
                   [[body(box=torso)], [body()], [], [], [], []])
        index.build(self.db, self.scope, "live-arc", lambda: Fake([[], [region(dim=512)], [], [], [], []]))
        user.mark(self.db, self.early, self.refs[0], "鹿", 0., .3, .24)
        self.mark(1)
        _, positive, _, _, _ = portrait_match.collect(
            self.db, self.scope, None, index.references(self.db, self.scope), {}, name="鹿")
        self.assertEqual(len(positive["live-body", "鹿"]), 2)
        self.assertEqual(len(positive["live-arc", "鹿"]), 1)
        self.assertEqual(len(positive["live", "鹿"]), 2)

    def test_second_detector_with_a_bystander_preserves_the_first_detectors_motion(self):
        self.build([[region()], [region(.1, OTHER)], [], [], [], []])
        index.build(self.db, self.scope, "live-arc", lambda: Fake([[region(dim=512)], [], [], [], [], []]))
        self.mark()
        self.motion(kind="live-arc", sequence=[([], [[1, 0, list(HEAD), .8]]), None, None, None])
        hit, = self.find(leads=True)["items"]
        self.assertTrue(hit["projected"])
        self.assertEqual(hit["kind"], "live-arc")

    def test_partial_upgrade_does_not_hide_a_direct_weak_face_behind_a_body_or_projection(self):
        self.build([[region()], [region(.33)], [], [region(.32)], [], []],
                   [[body()], [], [], [body(.95, (.45, .45, .58, .94))], [], []])
        alt = region(.05, OTHER, dim=512)
        index.build(self.db, self.scope, "live-arc",
                    lambda: Fake([[region(dim=512)], [alt], [], [alt], [], []]))
        self.mark()
        self.motion(kind="live-arc", sequence=[([], [[1, 0, list(HEAD), .9]]), None, None, None])
        self.assertEqual([i["status"] for i in self.find(kind="live-arc", leads=True)["items"]],
                         ["appearance", "continuity"])
        self.assertFalse(self.find()["items"])
        self.assertEqual([i["similarity"] for i in self.find(wider=True)["items"]], [.33, .32])
        questions = self.find(suggest=True)["items"]
        self.assertEqual([item["kind"] for item in questions], ["live", "live"])

    def test_body_link_requires_one_isolated_match_and_ends_at_a_cut(self):
        self.build([[region()], [], [], [], [], []],
                   [[body()], [body(.86)], [body(.90)], [], [], []])
        self.mark()
        self.motion(([], []))
        hit, = self.find()["items"]
        self.assertEqual((hit["status"], hit["pick"], hit["anchor"]["pick"]), ("continuity", 2, 1))
        self.assertEqual(hit["appearance"], .86)
        self.assertEqual(self.find(start=.5)["items"], [])
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (json.dumps({"cuts": [.9]}), reader._ref(self.refs[0])[0]))
        self.assertFalse(self.find()["items"])
        self.assertEqual(len(self.find(leads=True)["items"]), 2)

    def test_record_prefers_direct_face_over_larger_motion_or_clothing_score(self):
        self.build([[region()], [], [], [region(.55)], [], []],
                   [[body()], [], [], [body(.8)], [body(.83)], []])
        self.mark()
        self.motion(([], []))
        self.assertEqual(len(self.find()["items"]), 2)
        normal = portraits.find(self.db, self.scope, name="鹿")
        best, = normal["items"]
        self.assertEqual((best["pick"], best["status"]), (1, "similar"))

    def test_body_link_cannot_cross_a_scene_veto_or_promote_a_weak_anchor(self):
        self.build([[region()], [], [], [region(.44)], [], []],
                   [[body()], [body(.99)], [], [body(.8)], [body(.83)], []])
        self.mark()
        self.motion(sequence=[None, None, ([], []), None])
        self.assertEqual(self.motion()["reused"], 4)
        results = self.find()
        self.assertEqual(results["damaged"], 0)
        self.assertEqual([(h["episode"], h["pick"]) for h in results["items"]], [(2, 1)])
        leads = self.find(leads=True)["items"]
        self.assertEqual({(h["episode"], h["status"]) for h in leads}, {(1, "appearance"), (2, "continuity")})

    def test_a_weaker_backward_link_cannot_replace_supported_forward_motion(self):
        self.build([[region()], [region(.11)], [region(.4)], [], [], []],
                   [[body()], [body(.6)], [body(.65)], [], [], []])
        self.mark()
        self.motion(sequence=[([(0, 0, .55)], []), ([], []), None, None])
        direct, link = self.find()["items"]
        self.assertEqual((direct["pick"], link["pick"], link["strength"]), (3, 2, "supported"))
        self.assertEqual(link["anchor"]["pick"], 1)

    def test_adjacent_body_corroborates_an_independent_weak_face_only_at_the_same_position(self):
        self.build([[region()], [], [], [region(.44)], [region(.33)], [region(.2)]],
                   [[body()], [], [], [body(.5)], [body(.51)], [body(.52)]])
        self.mark()
        self.motion(([], []))
        direct, link = self.find()["items"]
        self.assertEqual((direct["pick"], link["pick"], link["head_similarity"]), (1, 2, .33))
        self.assertEqual(link["strength"], "supported")
        self.assertEqual(link["status"], "continuity")
        self.assertEqual(link["anchor"]["pick"], 1)
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (json.dumps({"cuts": [.5]}), reader._ref(self.refs[1])[0]))
        self.assertEqual([x["pick"] for x in self.find()["items"]], [1])
        self.assertEqual(self.find(leads=True)["items"][0]["status"], "weak")

    def test_successful_optical_flow_preserves_body_evidence_without_promoting_the_next_hop(self):
        self.build([[region()], [], [], [region(.44)], [region(.33)], [region(.12)]],
                   [[body()], [], [], [body(.5)], [body(.51)], [body(.52)]])
        self.mark()
        self.motion(sequence=[None, None, ([(0, 0, .9)], []), ([(0, 0, .9)], [])])
        direct, link = self.find()["items"]
        self.assertEqual((direct["pick"], link["pick"], link["head_similarity"]), (1, 2, .33))
        self.assertGreater(link["appearance"], .95)
        tail, = self.find(leads=True)["items"]
        self.assertEqual((tail["pick"], tail["anchor"]["pick"]), (3, 1))
        self.assertNotIn("head_similarity", tail)

    def test_near_identical_clothes_cannot_promote_two_marginal_faces(self):
        self.build([[region()], [], [], [region(.37)], [region(.31)], []],
                   [[body()], [], [], [body(.5)], [body(.51)], []])
        self.mark()
        self.motion(sequence=[None, None, ([(0, 0, .97)], []), None])
        self.assertEqual([x["pick"] for x in self.find()["items"]], [1])
        self.assertEqual([x["pick"] for x in self.find(wider=True)["items"]], [1, 2])

    def test_explicit_word_order_beats_a_higher_score_from_a_different_channel(self):
        self.build([[region()], [region(.55)], [], [region(.95)], [], []])
        self.mark()
        with patch("afterimage.cinema.find", return_value={"items": [{"ref": r} for r in self.refs]}):
            self.assertEqual([x["episode"] for x in self.find(words="小船")["items"]], [1, 2])
        self.assertEqual([x["episode"] for x in self.find()["items"]], [2, 1])

    def test_clothing_does_not_bypass_an_exclusion_on_overlapping_heads(self):
        mug = (.22, .11, .35, .27)
        self.build([[region()], [region(.12), region(.08, mug)], [], [], [], []],
                   [[body()], [body(.95, (.15, .25, .45, .95))], [], [], [], []])
        self.mark()
        self.motion(([], []))
        self.assertEqual(len(self.find()["items"]), 1)
        user.mark(self.db, self.early, self.refs[0], "鹿", 1., .3, .23, exclude=True)
        self.assertEqual(self.find()["items"], [])
        self.assertEqual(self.find(leads=True)["items"], [])

    def test_clothing_cannot_take_a_position_tracked_to_another_head_in_either_direction(self):
        self.build([[region(.12)], [region(), region(.1, OTHER)], [region(.11)], [], [], []],
                   [[body(.96)], [body()], [body(.97)], [], [], []])
        self.mark(1)
        self.motion(sequence=[([(0, 1, .9)], []), ([(1, 0, .9)], []), None, None])
        self.assertFalse(self.find()["items"])
        self.assertEqual([h["status"] for h in self.find(leads=True)["items"]], ["appearance", "appearance"])

    def test_overlapping_people_and_similar_clothing_do_not_extend_a_motion_guess(self):
        self.build([[region()], [], [], [], [], []],
                   [[body()], [body(.90), body(.88, OTHER)], [body(.91)], [], [], []])
        self.mark()
        self.motion(([], []))
        self.assertFalse(self.find()["items"])

    def test_context_sheet_has_one_markable_location_and_respects_time_and_cuts(self):
        self.build([[region()], [], [], [], [region(.80)], []])
        self.mark()
        with self.assertRaisesRegex(ValueError, "--out"):
            self.cli("portraits", "--name", "鹿", "--neighbors")
        prev = self.find()["items"]
        target = self.root / "左右图.jpg"
        args = ("--name", "鹿", "--neighbors", "--out", str(target), "--episodes", "2")
        with patch.object(portraits, "picture", wraps=portraits.picture) as load:
            result = self.cli("portraits", *args)
            self.assertEqual([c.args[2]["at"] for c in load.call_args_list], [0., 1., 2.])
        self.assertEqual(prev, result["items"])
        with Image.open(target) as im:
            self.assertEqual(im.size, (924, 212))
        with self.assertRaises(FileExistsError):
            self.cli("portraits", *args)
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (json.dumps({"cuts": [.8]}), reader._ref(self.refs[1])[0]))
        with patch.object(portraits, "picture", wraps=portraits.picture) as load:
            self.find(episodes=[2], neighbors=True, out=self.root/"限制.jpg", end=2.)
            self.assertEqual([c.args[2]["at"] for c in load.call_args_list], [1.])

    def test_unmatched_action_survives_without_a_portrait_and_never_gains_a_position(self):
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (json.dumps({"visible": "黑发少年抬手，随后转身。"}), reader._ref(self.refs[1])[0]))
        result = self.find(words="转身")
        self.assertFalse(result["items"])
        item, = result["unresolved"]
        self.assertEqual(item["ref"], self.refs[1])
        self.assertIn("黑发少年", item["text"])
        self.assertFalse({"name", "point", "pick", "box", "similarity"} & set(item))
        self.assertFalse(self.find(self.early, words="转身")["unresolved"])
        self.assertFalse(self.find(words="转身", episodes=[1])["unresolved"])
        self.assertNotIn("unresolved", self.find(words="转身", cue="鹿"))

    def test_scan_interleaves_once_before_pagination_and_keeps_unresolved_text_anonymous(self):
        for ep in range(3, 8):
            self.record(self.add(ep=ep), "red")
        self.scope = reader.Scope("甲", 7)
        self.db.execute("UPDATE notes SET body=?", (json.dumps({"visible": "黑发少年转身，手里有一把伞。"}),))
        self.build([[region()], [], [], [region(.95)], [], [], [region(.33)], [],
                    [region(.42)], [region(.78)], [region(.71)]])
        self.mark()
        before = list(self.db.iterdump())
        def page(offset, limit):
            return self.cli("portraits", "--words", "转身", "--scan", "--name", "鹿",
                            "--limit", str(limit), "--offset", str(offset), through="7")
        result = page(0, 20)
        self.assertEqual([x["status"] for x in result["items"]],
                         ["confirmed", "strong", "similar", "lead", "strong", "unresolved", "strong"])
        self.assertEqual(len({x["ref"] for x in result["items"]}), 7)
        self.assertEqual([p["next_offset"] for p in (page(0, 3), page(3, 3), page(6, 3))], [3, 6, None])
        self.assertEqual(result["items"], [x for i in (0, 3, 6) for x in page(i, 3)["items"]])
        self.assertEqual(page(12, 1)["items"], [])
        self.assertEqual(result["items"][0]["portrait_at"], 0.)
        unknown = result["items"][5]
        self.assertIn("转身", unknown["text"])
        self.assertFalse({"portrait_at", "name", "box", "point", "pick"} & set(unknown))
        self.assertEqual(before, list(self.db.iterdump()))

    def test_scan_keeps_top_action_even_when_later_records_have_named_matches(self):
        self.record(self.add(ep=3), "blue")
        self.scope = reader.Scope("甲", 3)
        self.build([[region()], [], [], [], [], [], [region(.95)]])
        self.mark()
        # A character in the first frame must not acquire the other person's action.
        note = "图1 少年停在窗边。图3 切到一名女子撑伞。"
        self.db.execute("UPDATE notes SET body=?", (json.dumps({"visible": note}),))
        self.db.execute("UPDATE notes SET body=? WHERE version=?",
                        (json.dumps({"visible": "雨中撑伞", "flags": ["有遮挡"]}), reader._ref(self.refs[1])[0]))
        result = portraits.find(self.db, self.scope, name="鹿", words="雨中撑伞", scan=True, limit=2)
        named, action = result["items"]
        self.assertEqual(action["status"], "unresolved")
        self.assertEqual(action["ref"], self.refs[1])
        self.assertEqual(action["flags"], ["有遮挡"])
        self.assertEqual(named["status"], "confirmed")
        self.assertIn("女子撑伞", named["text"])
        self.assertNotIn("name", named)
        self.assertIn("动作可能是别人做的", result["notice"])

    def test_scan_respects_late_names_without_an_index_and_keeps_corrections(self):
        self.db.execute("UPDATE notes SET body=?", (json.dumps({"visible": "背影停在门口。"}),))
        opts = dict(scan=True, words="门口", name="鹿")
        def read(scope, **kw):
            return portraits.find(self.db, scope, **opts, **kw)
        early = read(self.early)
        self.mark(1, episode=1, visible_from="1")
        self.assertEqual(read(self.early)["items"][0]["status"], "confirmed")
        limited, = read(self.early, start=1.5)["items"]
        self.assertEqual(limited["status"], "unresolved")
        self.assertTrue(limited["overlaps_edge"])
        self.assertEqual(read(reader.Scope("甲", 1, 3.9))["items"], [])
        self.assertEqual(early["indexed"], 0)
        self.assertEqual(read(self.scope, episodes=[2])["items"][0]["status"], "unresolved")
        baseline = read(self.early)
        user.mark(self.db, self.scope, self.refs[0], "鹿", 1., .3, .3, exclude=True)
        user.check(self.db, self.scope, self.refs[0], "correction", "门外还有一个人")
        self.assertEqual(read(self.early), baseline)
        row, = read(self.scope, episodes=[1])["items"]
        self.assertEqual(row["status"], "unresolved")
        self.assertEqual(row["user_check"]["comment"], "门外还有一个人")
        for kw in ({"out": self.root/"test.jpg"}, {"leads": True}, {"cue": "鹿"}, {"all_frames": True}):
            with self.assertRaises(ValueError):
                read(self.scope, **kw)
        with self.assertRaises(ValueError):
            portraits.find(self.db, self.scope, name="鹿", scan=True)
        with self.assertRaises(ValueError):
            self.cli("portraits", "--scan", "--words", "背影")
