import gc
import json
import os
import re
import tempfile
import unittest

import academic_server


class PublicReviewsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = os.path.join(self.tmpdir.name, "test_reviews.db")
        self.orig_db_path = academic_server.DB_PATH
        academic_server.DB_PATH = self.db_path
        academic_server._ensure_core_tables()
        academic_server._rate_limit_records.clear()
        self.client = academic_server.app.test_client()

    def tearDown(self):
        academic_server.DB_PATH = self.orig_db_path
        academic_server._rate_limit_records.clear()
        gc.collect()
        self.tmpdir.cleanup()

    def test_empty_reviews_response(self):
        res = self.client.get("/api/public/reviews")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["reviews"], [])
        self.assertEqual(data["average_rating"], 0.0)
        self.assertEqual(data["total_count"], 0)

    def test_post_and_get_review_publishes_immediately(self):
        res = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.10"},
            json={
                "author_name": "Lena Schneider",
                "role_or_project": "Projektteam / Realschule plus Untermosel",
                "rating": 5,
                "comment": "Super übersichtliche Plattform für unsere Projektarbeit im Team!",
                "website": "",
            },
        )
        self.assertEqual(res.status_code, 201)
        body = res.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["average_rating"], 5.0)
        self.assertEqual(body["total_count"], 1)

        review = body["review"]
        self.assertEqual(review["author_name"], "Lena Schneider")
        self.assertEqual(review["role_or_project"], "Projektteam / Realschule plus Untermosel")
        self.assertEqual(review["rating"], 5)
        self.assertNotIn("author_email", review)
        self.assertNotIn("google_review_opt_in", review)

        get_res = self.client.get("/api/public/reviews")
        self.assertEqual(get_res.status_code, 200)
        get_data = get_res.get_json()
        self.assertEqual(get_data["total_count"], 1)
        self.assertEqual(get_data["average_rating"], 5.0)
        self.assertEqual(len(get_data["reviews"]), 1)
        self.assertEqual(get_data["reviews"][0]["author_name"], "Lena Schneider")
        self.assertNotIn("author_email", get_data["reviews"][0])
        self.assertNotIn("google_review_opt_in", get_data["reviews"][0])

    def test_required_author_name_and_field_validation(self):
        # Missing / too short author_name
        res_missing_name = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.20"},
            json={"author_name": "A", "rating": 5, "comment": "Sehr gute Plattform für unser Team."},
        )
        self.assertEqual(res_missing_name.status_code, 400)

        # Invalid rating
        res_bad_rating = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.21"},
            json={"author_name": "Max Mustermann", "rating": 6, "comment": "Sehr gute Plattform für unser Team."},
        )
        self.assertEqual(res_bad_rating.status_code, 400)

        # Too short comment (< 10 chars)
        res_short_comment = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.22"},
            json={"author_name": "Max Mustermann", "rating": 4, "comment": "Zu kurz"},
        )
        self.assertEqual(res_short_comment.status_code, 400)

    def test_html_sanitization_strips_tags(self):
        res = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.30"},
            json={
                "author_name": "<b>Jonas</b> <script>alert(1)</script> Weber",
                "role_or_project": "<i>Informatik</i> Team A",
                "rating": 4,
                "comment": "Tolles <img src=x onerror=alert(1)> Tool für <strong>Arbeitspakete</strong> und Abgaben!",
                "website": "",
            },
        )
        self.assertEqual(res.status_code, 201)
        review = res.get_json()["review"]
        self.assertNotIn("<", review["author_name"])
        self.assertNotIn(">", review["author_name"])
        self.assertNotIn("<", review["role_or_project"])
        self.assertNotIn("<", review["comment"])
        self.assertIn("Jonas", review["author_name"])
        self.assertIn("Arbeitspakete", review["comment"])

    def test_honeypot_rejects_bot_submission(self):
        res = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.40"},
            json={
                "author_name": "Spam Bot",
                "rating": 5,
                "comment": "Automated spam message with enough characters.",
                "website": "https://spam.example.com",
            },
        )
        self.assertEqual(res.status_code, 400)

        get_res = self.client.get("/api/public/reviews")
        self.assertEqual(get_res.get_json()["total_count"], 0)

    def test_rate_limit_allows_three_per_hour_and_blocks_fourth(self):
        ip = "203.0.113.50"
        for i in range(3):
            res = self.client.post(
                "/api/public/reviews",
                environ_base={"REMOTE_ADDR": ip},
                json={
                    "author_name": f"Student {i + 1}",
                    "rating": 5 if i < 2 else 2,
                    "comment": f"Das ist Bewertung Nummer {i + 1} für unser Projektteam.",
                    "website": "",
                },
            )
            self.assertEqual(res.status_code, 201, f"Submission {i + 1} should succeed")

        res_4th = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": ip},
            json={
                "author_name": "Student 4",
                "rating": 5,
                "comment": "Diese vierte Bewertung sollte begrenzt werden.",
                "website": "",
            },
        )
        self.assertEqual(res_4th.status_code, 429)

        # Verify average rating calculation: (5 + 5 + 2) / 3 = 4.0
        get_res = self.client.get("/api/public/reviews")
        data = get_res.get_json()
        self.assertEqual(data["total_count"], 3)
        self.assertEqual(data["average_rating"], 4.0)

    def test_homepage_ssr_reviews_and_dynamic_aggregate_rating_json_ld(self):
        # 1. With 0 reviews: valid JSON-LD without AggregateRating, clean canonical, #bewertung hash hook
        res_empty = self.client.get("/")
        self.assertEqual(res_empty.status_code, 200)
        html_empty = res_empty.get_data(as_text=True)
        res_empty.close()
        self.assertIn('<link rel="canonical" href="https://hub.sundeck-consulting.de/">', html_empty)
        self.assertIn('id="bewertung"', html_empty)
        self.assertIn("['#bewertung', '#write-review']", html_empty)

        ld_match_empty = re.search(r'<script type="application/ld\+json">(.*?)</script>', html_empty, re.S)
        self.assertIsNotNone(ld_match_empty)
        ld_empty = json.loads(ld_match_empty.group(1))
        webapp_empty = next(n for n in ld_empty["@graph"] if n.get("@type") == "WebApplication")
        self.assertNotIn("aggregateRating", webapp_empty)
        self.assertNotIn("review", webapp_empty)

        # 2. Submit two reviews
        r1 = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.60"},
            json={
                "author_name": "Clara Hoffmann",
                "role_or_project": "Hochschule Koblenz",
                "rating": 5,
                "comment": "Klare Struktur für alle Arbeitspakete und super einfache Abgabe!",
                "website": "",
            },
        )
        self.assertEqual(r1.status_code, 201)

        r2 = self.client.post(
            "/api/public/reviews",
            environ_base={"REMOTE_ADDR": "203.0.113.61"},
            json={
                "author_name": "Tim Becker",
                "role_or_project": "Projektteam Beta",
                "rating": 4,
                "comment": "Schneller OTP-Login ohne Passwortstress und top Übersicht im Team.",
                "website": "",
            },
        )
        self.assertEqual(r2.status_code, 201)

        # 3. GET / now includes server-rendered review HTML AND valid AggregateRating + Review JSON-LD
        res_populated = self.client.get("/")
        self.assertEqual(res_populated.status_code, 200)
        html_pop = res_populated.get_data(as_text=True)
        res_populated.close()

        # Server-rendered review cards present directly in raw HTML (no JS needed)
        self.assertIn("Clara Hoffmann", html_pop)
        self.assertIn("Hochschule Koblenz", html_pop)
        self.assertIn("Klare Struktur für alle Arbeitspakete und super einfache Abgabe!", html_pop)
        self.assertIn("Tim Becker", html_pop)
        self.assertNotIn("<!-- SSR_REVIEWS_CARDS -->", html_pop)
        self.assertNotIn("<!-- SSR_REVIEWS_JSON -->", html_pop)

        # Dynamic AggregateRating & Review JSON-LD inside WebApplication node
        ld_match = re.search(r'<script type="application/ld\+json">(.*?)</script>', html_pop, re.S)
        self.assertIsNotNone(ld_match)
        ld_data = json.loads(ld_match.group(1))
        webapp = next(n for n in ld_data["@graph"] if n.get("@type") == "WebApplication")
        self.assertIn("aggregateRating", webapp)
        self.assertEqual(webapp["aggregateRating"]["@type"], "AggregateRating")
        self.assertEqual(webapp["aggregateRating"]["ratingValue"], 4.5)
        self.assertEqual(webapp["aggregateRating"]["reviewCount"], 2)
        self.assertEqual(len(webapp["review"]), 2)
        self.assertEqual(webapp["review"][0]["@type"], "Review")
        self.assertEqual(webapp["review"][0]["author"]["@type"], "Person")
        self.assertIn(webapp["review"][0]["author"]["name"], {"Clara Hoffmann", "Tim Becker"})


if __name__ == "__main__":
    unittest.main()
