"""Network-free regression tests for routing, delivery, jobs and search."""

import io
import json
import os
import re
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest import mock

sys.modules.setdefault("feedparser", types.SimpleNamespace(parse=lambda _url: None))
requests_module = types.ModuleType("requests")
requests_module.post = lambda *_args, **_kwargs: None
requests_module.get = lambda *_args, **_kwargs: None
sys.modules.setdefault("requests", requests_module)
translator_module = types.ModuleType("deep_translator")
translator_module.GoogleTranslator = object
sys.modules.setdefault("deep_translator", translator_module)

import bilingual_news as bot
from news_history import load_recent_news_history
from news_policy import classify_geography, is_duplicate, story_is_full

PAGE = "https://www.notion.so/Story-0123456789abcdef0123456789abcdef"
VIDEO = "https://www.notion.so/Video-fedcba9876543210fedcba9876543210"
TOPICS = {"local_thread_id": 101, "international_thread_id": 202}


def reply(status, body=None):
    return mock.Mock(status_code=status, json=lambda: body or {}, text="")


def article(title, published=None):
    return types.SimpleNamespace(title=title, summary="", link="https://example.com/" + title.replace(" ", "-"),
                                 published_parsed=(published or datetime.now(timezone.utc)).utctimetuple())


def quiet(test):
    def wrapper(self, *args):
        with redirect_stdout(io.StringIO()):
            return test(self, *args)
    return wrapper


class RealHeadlineTests(unittest.TestCase):
    def test_malaysian_headlines_that_used_to_be_dropped_are_local(self):
        for title in (
            "King grants royal assent to six Bills passed by Parliament - Malay Mail",
            "Parliament passes six Bills, examines security force integrity - NST Online",
            "Several to be charged in Tabung Haji RCI probe - Free Malaysia Today",
            "Baru Bian seeks to annul RM10mil bond suit, says court lacks jurisdiction - Free Malaysia Today",
            "Jika sehari lagi pun saya tetap lawan rasuah - Anwar - Berita Harian",
            "SPM Exam Paper Leak: Investigation Papers Sent To AGC - Bernama",
            "Police Explain Warrantless Arrest Of Former Sungei Ujong Undang - Bernama",
            "Nearly half of M’sians currently detained abroad held over drug offences - Free Malaysia Today",
            "Dewan Rakyat passes new mediation law aligned with Singapore Convention standards - NST Online",
        ):
            with self.subTest(title=title):
                self.assertEqual(classify_geography(title), "local")

    def test_foreign_headlines_that_used_to_be_dropped_are_international(self):
        for title in (
            "Supreme Court will consider deportations of people to other countries - AP News",
            "Azerbaijani opposition leader given 17 years in prison on coup charges - Reuters",
            "A Kenyan court nullifies a $2.5B health deal - AP News",
            "Former ICC judge Navi Pillay wins 2026 Nobel Peace Prize - Reuters",
            "UK Parliament passes a new bill - The Star",
            "King Charles gives royal assent to bill - Malay Mail",
        ):
            with self.subTest(title=title):
                self.assertEqual(classify_geography(title), "international")

    def test_courts_and_police_with_no_clue_are_still_held_back(self):
        for title in ("Court hears appeal - Reuters", "Police Arrest Man Over Alleged Assault",
                      "Parliament passes bill", "Parliament passes bill - Reuters"):
            with self.subTest(title=title):
                self.assertIsNone(classify_geography(title))

    def test_malaysian_names_and_legal_wording_count(self):
        for title in (
            "Bukit Aman intensifies manhunt for organised crime fugitives - NST Online",
            "Jana Wibawa trial: significant gap in evidence, says defence counsel - The Star",
            "Farmer jailed 40 years, given 12 lashes for killing 3-month-old son - NST Online",
            "Scope of exam leakage probe widens - The Star",
            "Landmark admiralty Bill passed, ending reliance on UK law dating to 1964 - NST Online",
        ):
            with self.subTest(title=title):
                self.assertEqual(classify_geography(title), "local")
        for title in (
            "Teens charged with murder in killing of chef on NY subway - NST Online",
            "Mother of Philippine undergrad seeks justice over hazing death - The Star",
            "UK introduces life sentence for adults who have sex with under-16s - Free Malaysia Today",
            "New UK law bans phones in schools - The Star",
        ):
            with self.subTest(title=title):
                self.assertEqual(classify_geography(title), "international")

    def test_local_searches_ask_for_the_past_day_first(self):
        for url in bot.LOCAL_FEED_URLS:
            self.assertIn("q=when%3A1d+", url)

    def test_legal_filter_matches_whole_words(self):
        for title in ("Company posts RM2 billion quarterly sales", "Bright outlook for palm oil exports",
                      "Hospital to administer new flu vaccine", "Charger maker opens second factory",
                      "Badminton court bookings open", "Flood aid reaches village - Malaysia Gazette",
                      "In Dewan Rakyat today: healthcare access gap and Budget debate",
                      "Ruling coalition leaders meet over seats", "Border patrol seizes 80kg of drugs",
                     "Fuel review due as electricity bill relief nears expiry"):
            with self.subTest(title=title):
                self.assertFalse(bot.is_genuinely_legal_or_political(title, ""))
        for title in ("Five fail in bid to halt contempt proceedings", "King grants royal assent to seven Acts",
                      "Serbia indicts seven for smuggling explosives",
                      "Dewan Rakyat approves bill on sports bodies", "Lebih RM100 juta disita SPRM",
                      "Govt objects to Malaysian Bar's challenge", "PAC flags weaknesses in procurement",
                      "Skandal 1MDB jadi pengajaran"):
            with self.subTest(title=title):
                self.assertTrue(bot.is_genuinely_legal_or_political(title, ""))


class NationalStoryTests(unittest.TestCase):
    """Law-related is not only courtrooms: exam leaks, killings and abuse count too."""

    def test_exam_leak_and_killing_stories_are_kept(self):
        for title in (
            "SPM resit papers to run from Jan 11 to 18 - The Star",
            "Supervisor among three teachers held over SPM leak - The Star",
            "Soalan SPM bocor: Peperiksaan dijadual semula pada Januari - Portal Berita RTM",
            "Teacher found dead with suspected gunshot wounds at Marudi school - Free Malaysia Today",
            "Penganggur dipenjara 15 tahun bunuh rakan - Utusan Malaysia",
            "Babysitter claims trial to neglect charge over boy's death - NST Online",
        ):
            with self.subTest(title=title):
                self.assertTrue(bot.is_genuinely_legal_or_political(title, ""))
                self.assertNotEqual(classify_geography(title), "international")

    def test_accidents_suicide_leaks_and_films_are_not(self):
        for title in (
            "4,276 killed on Malaysian roads from January to August",
            "Kes bunuh diri meningkat 143 peratus - Berita Harian",
            "Gas leak forces factory evacuation in Klang",
            "#SHOWBIZ: Malaysian action thriller Dibunuh atau Membunuh spotlights victims",
            "Strike hits Kyiv suburb, killing 3",
        ):
            with self.subTest(title=title):
                self.assertFalse(bot.is_genuinely_legal_or_political(title, ""))

    def test_crime_stories_with_malaysian_wording_are_local(self):
        for title in (
            "Man sentenced to 40 years' jail, 12 strokes of cane for killing infant son - Free Malaysia Today",
            "Kes bunuh Irene Sofiya: Rakan sekelas lelaki direman 6 hari - Berita Harian",
            "Man charged with killing brother in Pendang - Free Malaysia Today",
        ):
            with self.subTest(title=title):
                self.assertEqual(classify_geography(title), "local")

    def test_a_reissue_tagged_updated_is_not_posted_again(self):
        posted = [{"title": "Nowhere to hide for crime fugitives - NST Online", "link": "https://a"}]
        self.assertTrue(is_duplicate("[UPDATED] Nowhere to hide for crime fugitives - NST Online", "https://b", posted))

    def test_only_recent_posts_count_towards_the_story_limit(self):
        now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        posted = [{"title": "SPM paper leak: three teachers charged", "link": "https://a"},
                  {"title": "SPM paper leak: police record statements", "link": "https://b"}]
        title = "SPM paper leak candidates to resit in January"
        for created, full in (("2026-12-09T01:00:00.000Z", True), ("2026-12-08T06:00:00.000Z", True),
                              ("2026-12-07T01:00:00.000Z", False)):
            with self.subTest(created=created):
                self.assertEqual(story_is_full(title, [dict(r, created=created) for r in posted], now), full)
        # So are different Bills passed on the same day.
        self.assertFalse(story_is_full("Dewan Rakyat passes Education (Amendment) Bill", [
            {"title": "Dewan Rakyat passes Penal Code (Amendment) Bill", "link": "https://e"},
            {"title": "Dewan Rakyat passes Housing (Amendment) Bill", "link": "https://f"}], now))
        # Different crimes in the same city are different stories.
        self.assertFalse(story_is_full("Police arrest woman for murder in Kuala Lumpur", [
            {"title": "Police arrest man for murder in Kuala Lumpur", "link": "https://c"},
            {"title": "Datuk Seri charged with fraud in Kuala Lumpur", "link": "https://d"}], now))


class DeliveryTests(unittest.TestCase):
    def run_pipeline(self, entries, send_result):
        feeds = {bot.LOCAL_FEED_URLS[0]: entries}
        history = []
        with mock.patch.object(bot, "NOTION_TOKEN", "unit-test"), \
                mock.patch.object(bot, "load_news_topics", return_value=TOPICS), \
                mock.patch.object(bot, "load_recent_news_history", return_value=history), \
                mock.patch.object(bot, "fetch_news_feed",
                                  side_effect=lambda url: types.SimpleNamespace(entries=feeds.get(url, []))), \
                mock.patch.object(bot, "already_in_notion", return_value=False), \
                mock.patch.object(bot, "bilingual_titles", side_effect=lambda title: (title, title)), \
                mock.patch.object(bot, "ai_lens", return_value=None) as analyse, \
                mock.patch.object(bot, "push_to_notion", return_value=PAGE) as archive, \
                mock.patch.object(bot, "push_video_to_notion", return_value=VIDEO), \
                mock.patch.object(bot, "tg", return_value=send_result), \
                mock.patch.object(bot.requests, "patch", create=True, return_value=reply(200)) as undo, \
                mock.patch.object(bot.time, "sleep"):
            count = bot.fetch_and_post_news()
        return count, history, undo, analyse, archive

    @quiet
    def test_one_big_story_cannot_flood_the_topic(self):
        story = ["SPM paper leak: three teachers charged in Ipoh court",
                 "Anwar wants action over SPM paper leak, police told",
                 "SPM paper leak candidates to resit in January, minister says",
                 "Police record statements over SPM paper leak"]
        others = ["Police arrest man for murder in Klang", "Police arrest woman for murder in Muar"]
        count = self.run_pipeline([article(title) for title in story + others], reply(200))[0]
        self.assertEqual(count, 1 + len(others))

    @quiet
    def test_failed_send_is_not_recorded_as_posted(self):
        entries = [article("Malaysia court case one"), article("Malaysia court case two")]
        for result in (None, reply(500), reply(400, {"description": "Bad Request: message thread not found"})):
            with self.subTest(result=result):
                count, history, undo, analyse, archive = self.run_pipeline(entries, result)
                self.assertEqual((count, history), (0, []))
                # Both Notion pages are archived so the next run retries the story ...
                self.assertEqual([call.kwargs["json"] for call in undo.call_args_list], [{"archived": True}] * 2)
                # ... and a broken destination costs one attempt per run, not twenty.
                self.assertEqual((analyse.call_count, archive.call_count), (1, 1))

    @quiet
    def test_message_telegram_can_never_accept_is_not_retried_forever(self):
        result = reply(400, {"description": "Bad Request: BUTTON_URL_INVALID"})
        count, _, undo, _, _ = self.run_pipeline([article("Malaysia court case")], result)
        self.assertEqual(count, 1)
        undo.assert_not_called()

    @quiet
    def test_rate_limit_waits_and_retries(self):
        limited = reply(429, {"parameters": {"retry_after": 7}})
        with mock.patch.object(bot, "tg", side_effect=[limited, reply(200)]) as send, \
                mock.patch.object(bot.time, "sleep") as sleep:
            self.assertTrue(bot._deliver({"chat_id": 1, "text": "x"}))
        self.assertEqual(send.call_count, 2)
        sleep.assert_called_once_with(8)

    @quiet
    def test_long_analysis_stays_valid_html_within_telegram_limit(self):
        analysis = bot._normalise_analysis({"lens": {"label": "Judicial Review"}, "brief": {
            "facts": "<&> " * 2000, "statute": "A" * 5000, "importance": "B" * 5000}})
        with mock.patch.object(bot, "news_thread_id", return_value=101), \
                mock.patch.object(bot, "tg", return_value=reply(200)) as send:
            bot.send_news_message("T" * 900, "U" * 900, "Today", "***", PAGE, "https://example.com", analysis)
        text = send.call_args.args[1]["text"]
        self.assertEqual(text.count("<b>"), text.count("</b>"))
        self.assertNotRegex(text, r"&(?!amp;|lt;|gt;)")
        visible = re.sub(r"</?[bi]>", "", text).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        self.assertLessEqual(len(visible), 4096)

    def test_badly_shaped_ai_json_cannot_crash_the_page_builders(self):
        analysis = bot._normalise_analysis({"brief": "just text", "areas": "Criminal", "lens": {"label": {"x": 1}},
                                            "interview": {"followups": "Why?"}, "ratings": [1],
                                            "video": {"script": ["a"], "beats": ["b"], "hooks": "Hook"}})
        self.assertEqual(analysis["areas"], ["Criminal"])
        bot.build_blocks("t", "t", "https://x", "today", "*", analysis)
        bot.build_video_blocks("t", "t", "https://x", "today", analysis)
        for useless in ([], "text", {}, {"areas": ["x"]}):
            self.assertIsNone(bot._normalise_analysis(useless))

    @quiet
    def test_dates_are_malaysian(self):
        published = datetime.now(timezone.utc).replace(hour=20, minute=0)
        if published > datetime.now(timezone.utc):
            published = datetime.fromtimestamp(published.timestamp() - 86400, timezone.utc)
        with mock.patch.object(bot, "send_news_message") as send, \
                mock.patch.object(bot, "NOTION_TOKEN", "unit-test"), \
                mock.patch.object(bot, "load_news_topics", return_value=TOPICS), \
                mock.patch.object(bot, "load_recent_news_history", return_value=[]), \
                mock.patch.object(bot, "fetch_news_feed", side_effect=lambda url: types.SimpleNamespace(
                    entries=[article("Malaysia court case", published)] if url == bot.LOCAL_FEED_URLS[0] else [])), \
                mock.patch.object(bot, "already_in_notion", return_value=False), \
                mock.patch.object(bot, "bilingual_titles", return_value=("", "")), \
                mock.patch.object(bot, "ai_lens", return_value=None), \
                mock.patch.object(bot, "push_to_notion", return_value=PAGE) as save, \
                mock.patch.object(bot, "push_video_to_notion", return_value=None), \
                mock.patch.object(bot.time, "sleep"):
            bot.fetch_and_post_news(minutes_window=3000)
        expected = published.astimezone(bot.MYT)
        self.assertNotEqual(expected.date(), published.date())
        self.assertEqual(save.call_args.args[4], expected.strftime("%Y-%m-%d"))
        self.assertEqual(send.call_args.args[2], expected.strftime("%d %B %Y"))


class JobTests(unittest.TestCase):
    def run_jobs(self, jobs):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as folder:
            os.chdir(folder)
            try:
                os.mkdir("jobs")
                for name, job in jobs.items():
                    with open(name, "w", encoding="utf-8") as fh:
                        json.dump(job, fh)
                return bot.run_pending_jobs()
            finally:
                os.chdir(old)

    @quiet
    def test_every_queued_job_runs_and_only_news_replaces_the_news_check(self):
        now = int(time.time())
        with mock.patch.object(bot, "_delete_repo_file") as delete, \
                mock.patch.object(bot, "run_search") as search, \
                mock.patch.object(bot, "fetch_and_post_news", return_value=0) as fetch, \
                mock.patch.object(bot, "_send") as send:
            checked = self.run_jobs({
                "job.json": {"type": "search", "query": "2026-12-01", "chat_id": 5, "ts": now},
                "jobs/1-a.json": {"type": "search", "query": "2026-12-02", "chat_id": 5, "ts": now,
                                  "message_thread_id": 9},
            })
            self.assertFalse(checked)
            self.assertEqual([c.args[1] for c in search.call_args_list], ["2026-12-01", "2026-12-02"])
            self.assertEqual(search.call_args.kwargs["thread"], 9)
            self.assertEqual([c.args[0] for c in delete.call_args_list], ["job.json", "jobs/1-a.json"])
            fetch.assert_not_called()
            self.assertTrue(self.run_jobs({"jobs/2-b.json": {
                "type": "news", "chat_id": 5, "message_thread_id": 2027, "ts": now}}))
            self.assertEqual(send.call_args.kwargs["thread"], 2027)

    @quiet
    def test_expired_and_already_cancelled_jobs_say_so(self):
        base = {"type": "vtest", "chat_id": 5, "progress_msg_id": 77}
        with mock.patch.object(bot, "_delete_repo_file"), mock.patch.object(bot, "render_and_send") as render, \
                mock.patch.object(bot, "_edit") as edit, mock.patch.object(bot, "_is_cancelled", return_value=True):
            self.run_jobs({"jobs/1.json": dict(base, ts=int(time.time()) - 3000)})
            self.assertIn("expired", edit.call_args.args[2])
            self.run_jobs({"jobs/2.json": dict(base, ts=int(time.time()))})
            self.assertIn("Cancelled", edit.call_args.args[2])
        render.assert_not_called()

    def render(self, cancelled):
        """Drive render_and_send with a renderer that, like video_maker, ignores
        ordinary errors raised by its progress callback."""
        def fake_render(title, script, broll, out, progress=None, **_):
            for pct in (10, 50):
                try:
                    progress(pct, "Working")
                except Exception:
                    pass

        fake = types.SimpleNamespace(render=fake_render)
        with mock.patch.dict(sys.modules, {"video_maker": fake}), \
                mock.patch.object(bot, "_ensure_video_deps"), mock.patch.object(bot, "tg") as telegram, \
                mock.patch.object(bot, "_is_cancelled", return_value=cancelled), \
                mock.patch.object(bot, "_is_paused", return_value=False), \
                mock.patch.object(bot, "_flag_exists", return_value=cancelled), \
                mock.patch.object(bot, "_delete_repo_file") as delete, \
                mock.patch.object(bot, "_send_video", return_value=reply(200)) as upload:
            bot.render_and_send(5, "Title", "Script", [], mid=77, cancel_id=77, toon=False)
        edits = [c.args[1] for c in telegram.call_args_list if c.args[0] == "editMessageText"]
        return edits, upload, delete

    def test_cancel_stops_the_render_and_clears_the_flag(self):
        edits, upload, delete = self.render(cancelled=True)
        upload.assert_not_called()
        self.assertIn("Cancelled", edits[-1]["text"])
        self.assertIn("cancel_77.flag", [c.args[0] for c in delete.call_args_list])

    def test_progress_edits_keep_the_pause_and_cancel_buttons(self):
        edits, upload, _ = self.render(cancelled=False)
        upload.assert_called_once()
        progress = [e for e in edits if "%" in e["text"]]
        self.assertTrue(progress)
        for edit in progress:
            self.assertEqual([b["callback_data"] for b in edit["reply_markup"]["inline_keyboard"][0]],
                             ["p:77", "x:77"])
        self.assertNotIn("reply_markup", edits[-1])   # buttons go once the video is ready

    @quiet
    def test_repo_file_delete_retries_a_conflicting_commit(self):
        found = reply(200, {"sha": "abc"})
        with mock.patch.object(bot.requests, "get", return_value=found), \
                mock.patch.object(bot.requests, "delete", create=True, side_effect=[reply(409), reply(200)]) as rm, \
                mock.patch.object(bot.time, "sleep"):
            self.assertTrue(bot._delete_repo_file("jobs/1.json"))
        self.assertEqual(rm.call_count, 2)


class SearchTests(unittest.TestCase):
    @staticmethod
    def page(name, link, url):
        return {"url": url, "properties": {"Name": {"title": [{"plain_text": name}]}, "Source Link": {"url": link}}}

    def search(self, response):
        with mock.patch.object(bot, "NOTION_TOKEN", "unit-test"), \
                mock.patch.object(bot.requests, "post", return_value=response), \
                mock.patch.object(bot, "tg") as telegram, mock.patch.object(bot.time, "sleep"):
            bot.run_search(5, "/search 8 December 2026", thread=9)
        return [c.args[1] for c in telegram.call_args_list]

    def test_lists_each_article_once_with_escaped_title_in_the_same_topic(self):
        results = [self.page("🎬 A <b> & B", "https://s/1", VIDEO), self.page("A <b> & B", "https://s/1", PAGE)]
        sent = self.search(reply(200, {"results": results, "has_more": False}))
        self.assertEqual(len(sent), 1)
        self.assertIn("1 article(s) on 08 December 2026", sent[0]["text"])
        self.assertIn("A &lt;b&gt; &amp; B", sent[0]["text"])


class RelatableNewsAndPrepTests(unittest.TestCase):
    def test_international_feeds_ask_for_past_day_first(self):
        for url in bot.INTERNATIONAL_FEED_URLS:
            self.assertIn("q=when%3A1d+", url)

    def test_everyday_impact_policy_and_economy_headlines_pass_filter(self):
        for title in (
            "Putrajaya confirms RON95 subsidy changes for T15 earners - Malay Mail",
            "EPF announces new flexible account withdrawal rules - The Star",
            "US tariffs on Asian tech exports rattle Malaysian chipmakers - Reuters",
            "Bank Negara holds interest rate steady amid inflation concerns - Bernama",
        ):
            with self.subTest(title=title):
                self.assertTrue(bot.is_genuinely_legal_or_political(title, ""))

    @quiet
    def test_low_impact_story_rejected_by_ai_is_not_posted_or_saved(self):
        feeds = {bot.LOCAL_FEED_URLS[0]: [article("Malaysia police arrest man for stealing phone")]}
        skipped = bot._normalise_analysis({"worth_posting": False, "skip_reason": "petty local crime blotter"})
        with mock.patch.object(bot, "NOTION_TOKEN", "unit-test"), \
                mock.patch.object(bot, "load_news_topics", return_value=TOPICS), \
                mock.patch.object(bot, "load_recent_news_history", return_value=[]), \
                mock.patch.object(bot, "fetch_news_feed",
                                  side_effect=lambda url: types.SimpleNamespace(entries=feeds.get(url, []))), \
                mock.patch.object(bot, "already_in_notion", return_value=False), \
                mock.patch.object(bot, "bilingual_titles", side_effect=lambda t: (t, t)), \
                mock.patch.object(bot, "ai_lens", return_value=skipped), \
                mock.patch.object(bot, "push_to_notion") as archive, \
                mock.patch.object(bot, "send_news_message") as send:
            count = bot.fetch_and_post_news()
        self.assertEqual(count, 0)
        archive.assert_not_called()
        send.assert_not_called()

    def test_bbk_style_post_shows_relatable_sections_and_hides_missing_statute(self):
        analysis = bot._normalise_analysis({
            "worth_posting": True,
            "category": "💰 Wallet & Economy",
            "brief": {
                "facts": "Putrajaya announced targeted RON95 rules.",
                "affects_you": "Your petrol bill stays subsidised if you are in the bottom 85%.",
                "real_angle": "The government is testing how to cut subsidies without triggering voter backlash.",
                "statute": "Not identified in the supplied source",
            },
        })
        with mock.patch.object(bot, "news_thread_id", return_value=101), \
                mock.patch.object(bot, "tg", return_value=reply(200)) as send:
            bot.send_news_message("RON95 update", "Kemas kini RON95", "22 Dec 2026", "***", PAGE, "https://example.com", analysis)
        text = send.call_args.args[1]["text"]
        self.assertIn("💰 Wallet &amp; Economy", text)
        self.assertIn("What happened:", text)
        self.assertIn("Why it affects you:", text)
        self.assertIn("The real angle:", text)
        self.assertNotIn("Not identified in the supplied source", text)

    def test_run_prep_edits_progress_message_with_structured_law_brief(self):
        prep_data = {
            "title": "Sedition Act 1948",
            "jurisdiction": "Malaysia",
            "lens": {"label": "Constitutional Rights", "why": "Free speech vs public order."},
            "statute": "Sedition Act 1948; Federal Constitution Art 10",
            "principle": "Criminalises seditious tendency subject to constitutional limits.",
            "interview": {"insight": "Reform debate balances harmony and dissent.", "followups": ["Q1"], "model_answer": "Ans."},
            "ratings": {"legal_impact": 5, "interview_value": 5, "exam_relevance": 4},
        }
        with mock.patch.object(bot, "ai_law_prep", return_value=prep_data), \
                mock.patch.object(bot, "_edit") as edit:
            ok = bot.run_prep(5, "Sedition Act 1948", thread=303, mid=88)
        self.assertTrue(ok)
        self.assertIn("Sedition Act 1948", edit.call_args.args[2])
        self.assertIn("Interview Corner", edit.call_args.args[2])
        self.assertIn(VIDEO, sent[0]["text"])
        self.assertEqual(sent[0]["message_thread_id"], 9)

    @quiet
    def test_archive_outage_is_not_reported_as_no_news(self):
        sent = self.search(reply(503))
        self.assertIn("couldn't reach", sent[0]["text"])

    def test_busy_fortnight_returns_newest_records_instead_of_pausing(self):
        pages = iter(range(1000))

        def post(*_args, **_kwargs):
            n = next(pages)
            return reply(200, {"results": [self.page(f"Story {n}", f"https://s/{n}", PAGE)],
                               "has_more": True, "next_cursor": str(n)})

        with redirect_stdout(io.StringIO()):
            records = load_recent_news_history(post, "db", {})
        self.assertEqual(len(records), 50)
        self.assertEqual(records[0]["title"], "Story 0")


if __name__ == "__main__":
    unittest.main()
