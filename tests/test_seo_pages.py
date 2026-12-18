import json
import re
import unittest
import xml.etree.ElementTree as ET

from academic_server import app


class PublicSeoPagesTests(unittest.TestCase):
    PUBLIC_ROUTES = [
        (
            "/",
            "https://hub.sundeck-consulting.de/",
            {"WebSite", "Organization", "WebApplication", "FAQPage"},
        ),
        (
            "/projektplan-generator",
            "https://hub.sundeck-consulting.de/projektplan-generator",
            {"WebApplication", "BreadcrumbList", "FAQPage"},
        ),
        (
            "/trello-alternative-schule-dsgvo",
            "https://hub.sundeck-consulting.de/trello-alternative-schule-dsgvo",
            {"WebPage", "BreadcrumbList", "FAQPage"},
        ),
        (
            "/projektarbeit-hochschule-schule",
            "https://hub.sundeck-consulting.de/projektarbeit-hochschule-schule",
            {"Article", "BreadcrumbList", "FAQPage"},
        ),
        (
            "/legal",
            "https://hub.sundeck-consulting.de/legal",
            {"WebPage", "BreadcrumbList"},
        ),
    ]

    def setUp(self):
        self.client = app.test_client()

    def test_all_five_public_routes_serve_valid_seo_html_and_json_ld(self):
        for route, canonical, expected_types in self.PUBLIC_ROUTES:
            with self.subTest(route=route):
                res = self.client.get(route)
                self.assertEqual(res.status_code, 200)
                self.assertEqual(
                    res.headers.get("Cache-Control"),
                    "public, max-age=0, must-revalidate",
                )
                self.assertIsNone(res.headers.get("X-Robots-Tag"))
                html = res.get_data(as_text=True)
                res.close()

                # Core SEO tags
                self.assertIn('<html lang="de">', html)
                self.assertIn('<meta name="robots" content="index, follow">', html)
                self.assertIn(f'<link rel="canonical" href="{canonical}">', html)
                self.assertIn(f'hreflang="de-DE" href="{canonical}"', html)
                self.assertIn(f'hreflang="x-default" href="{canonical}"', html)
                self.assertIn("/assets/tailwind.min.css?v=20261211-seo", html)

                # DSGVO self-hosted assets (zero Google Fonts)
                self.assertNotIn("fonts.googleapis.com", html)
                self.assertNotIn("fonts.gstatic.com", html)

                # Valid JSON-LD @graph with required types
                ld_match = re.search(
                    r'<script type="application/ld\+json">(.*?)</script>',
                    html,
                    re.S,
                )
                self.assertIsNotNone(ld_match, f"Missing JSON-LD on {route}")
                ld_data = json.loads(ld_match.group(1))
                types_found = {
                    node.get("@type")
                    for node in ld_data.get("@graph", [ld_data])
                    if isinstance(node, dict)
                }
                self.assertTrue(
                    expected_types.issubset(types_found),
                    f"{route} missing JSON-LD types: {expected_types - types_found}",
                )

                # Internal cross-linking present on every public page
                self.assertIn('href="/projektplan-generator"', html)
                self.assertIn('href="/trello-alternative-schule-dsgvo"', html)
                self.assertIn('href="/projektarbeit-hochschule-schule"', html)

    def test_sitemap_contains_all_five_public_urls(self):
        res = self.client.get("/sitemap.xml")
        self.assertEqual(res.status_code, 200)
        xml_text = res.get_data(as_text=True)
        res.close()

        root = ET.fromstring(xml_text)
        locs = {
            el.text
            for el in root.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")
        }
        expected_locs = {canonical for _, canonical, _ in self.PUBLIC_ROUTES}
        self.assertEqual(locs, expected_locs)

    def test_robots_txt_allows_new_public_routes(self):
        res = self.client.get("/robots.txt")
        self.assertEqual(res.status_code, 200)
        txt = res.get_data(as_text=True)
        res.close()
        for route in [
            "/projektplan-generator",
            "/trello-alternative-schule-dsgvo",
            "/projektarbeit-hochschule-schule",
            "/legal",
        ]:
            self.assertIn(f"Allow: {route}", txt)
        self.assertIn("Disallow: /api/", txt)
        self.assertIn("Sitemap: https://hub.sundeck-consulting.de/sitemap.xml", txt)

    def test_projektplan_generator_has_interactive_templates_and_exports(self):
        res = self.client.get("/projektplan-generator")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        res.close()
        self.assertIn("Semesterprojekt Hochschule", html)
        self.assertIn("Schulprojekt / Oberstufe", html)
        self.assertIn("Abschlussarbeit / Bachelorarbeit", html)
        self.assertIn("exportCsv()", html)
        self.assertIn("exportMarkdown()", html)
        self.assertIn("printPlan()", html)


if __name__ == "__main__":
    unittest.main()
