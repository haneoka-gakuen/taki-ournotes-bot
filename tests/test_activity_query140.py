"""Activity tracks use actual event attributes and independent visual difficulty."""
from dataclasses import replace
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from ournotes_bot.domain.info_catalog import CHALLENGE_EVENT, TRIAL_EVENT
from ournotes_bot.query.activity_query import execute_activity
from ournotes_bot.rendering.activity_sheet import track
from ournotes_bot.rendering.event_gacha_html import build_event_gacha
from ournotes_bot.sources.haneoka.info_catalog import _event_songs
from test_info_queries import NOW, Repository, activity, catalog


def projection(event_type=CHALLENGE_EVENT, special=99, regular=2, *, invalid=False, legacy=False):
    rows = [
        dict(difficulty=0, difficultyName="easy", playLevel=6),
        dict(difficulty=1, difficultyName="normal", playLevel=14, displayLevel=14.0),
        dict(difficulty=2, difficultyName="hard", playLevel=20, displayLevel=20.5),
        dict(difficulty=3, difficultyName="expert", playLevel=23, displayLevel=23.9),
    ]
    if legacy:
        for row in rows:
            row.pop("displayLevel", None)
    if invalid:
        rows[2]["displayLevel"] = True
        rows[3]["displayLevel"] = float("nan")
    event = {"id": "10", "eventType": event_type}
    start = NOW - 100
    document = {"songs": {"100001": {"musicId": 100001, "musicTitle": ["Synthetic song"],
        "musicType": regular, "challengeEvents": [{"id":"10", "startAt":round(start * 1000),
        "musicType":special}], "difficulty": rows}}}
    return _event_songs(document, event, start, "r-00000000000000000000")[0]


def answer_for(song, event_type=CHALLENGE_EVENT):
    fields = {"challenge_songs": (song,)} if event_type == CHALLENGE_EVENT else {"trial_songs":(song,)}
    record = activity(10, "Synthetic activity", event_type_id=event_type, **fields)
    return execute_activity("10", Repository(catalog(activities=(record,))), now=NOW)


class ActivityQuery140Tests(unittest.TestCase):
    def test_challenge_all_attribute_and_fractional_display(self):
        song = projection()
        self.assertEqual(song.attribute, 99)
        self.assertEqual(song.regular_attribute, 2)
        self.assertEqual(dict(song.levels), {"EASY":6,"NORMAL":14,"HARD":20,"EXPERT":23})
        self.assertTrue(all(type(v) is int for _, v in song.levels))
        self.assertEqual(dict(song.visible_levels), {"EASY":6,"NORMAL":14.0,"HARD":20.5,"EXPERT":23.9})
        answer = answer_for(song)
        self.assertIn("全属性", answer.text)
        self.assertIn("23.9", answer.text)
        self.assertNotIn("属性未确认", answer.text)
        with patch("ournotes_bot.rendering.event_gacha_html.icon",
                   return_value=Image.new("RGBA",(68,68))) as icon:
            sheet = build_event_gacha(answer.views[0], lambda _: None)
            icon.assert_called_once_with("song/assets/attr99.png", (68,68))
        model = sheet.model["detail"]["tracks"][0]
        self.assertTrue(model["allAttribute"])
        self.assertEqual(model["regular"],"assets/type2.png")
        self.assertIn(model["event"], sheet.assets)
        with Image.open(BytesIO(sheet.assets[model["event"]])) as image:
            self.assertEqual(image.size,(68,68))
        self.assertEqual(model["levels"], [6,14.0,20.5,23.9])
        canvas=Mock()
        track(canvas,0,song.title,song.id,song.image_url,song,event_type=CHALLENGE_EVENT)
        self.assertTrue(any(c.args[0]=="song/assets/attr99.png" for c in canvas.picture.call_args_list))
        self.assertEqual([c.args[2] for c in canvas.difficulty.call_args_list],["6","14","20.5","23.9"])

    def test_trial_and_regular_attribute_do_not_gain_all_attribute(self):
        song=projection(TRIAL_EVENT,99,99)
        self.assertIsNone(song.attribute)
        self.assertIsNone(song.regular_attribute)
        # Rendering and text remain safe even if an invalid older in-memory
        # record bypasses projection.
        malformed=replace(song, attribute=99)
        answer=answer_for(malformed, TRIAL_EVENT)
        self.assertIn("属性未确认",answer.text)
        self.assertNotIn("全属性",answer.text)
        with patch("ournotes_bot.rendering.event_gacha_html.icon") as icon:
            sheet=build_event_gacha(answer.views[0],lambda _:None)
            icon.assert_not_called()
        model=sheet.model["detail"]["tracks"][0]
        self.assertFalse(model["allAttribute"])
        self.assertEqual(model["event"],"")
        canvas=Mock()
        track(canvas,0,song.title,song.id,song.image_url,malformed,event_type=TRIAL_EVENT)
        self.assertFalse(any(c.args[0]=="song/assets/attr99.png" for c in canvas.picture.call_args_list))

    def test_old_integer_and_invalid_display_contract(self):
        old=projection(special=1,legacy=True)
        self.assertEqual(old.levels,old.visible_levels)
        sheet=build_event_gacha(answer_for(old).views[0],lambda _:None)
        model=sheet.model["detail"]["tracks"][0]
        self.assertEqual(model["event"],"assets/type1.png")
        self.assertEqual(model["levels"],[6,14,20,23])
        # A missing view-specific display field falls back to scoring; an
        # explicitly malformed display field stays unknown and cannot leak NaN.
        bad=projection(invalid=True)
        self.assertEqual(dict(bad.levels)["EXPERT"],23)
        self.assertIsNone(dict(bad.visible_levels)["HARD"])
        self.assertIsNone(dict(bad.visible_levels)["EXPERT"])
        with patch("ournotes_bot.rendering.event_gacha_html.icon",return_value=None):
            missing=build_event_gacha(answer_for(bad).views[0],lambda _:None)
        model=missing.model["detail"]["tracks"][0]
        self.assertTrue(model["allAttribute"])
        self.assertEqual(model["event"],"")
        self.assertEqual(model["levels"],[6,14.0,None,None])
        canvas=Mock()
        track(canvas,0,bad.title,bad.id,bad.image_url,bad,event_type=CHALLENGE_EVENT)
        self.assertEqual([c.args[2] for c in canvas.difficulty.call_args_list],["6","14","未知","未知"])
