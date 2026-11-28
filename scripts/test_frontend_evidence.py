"""Offline provenance and confidence checks for frontend identification."""

import unittest

from tools.frontend import _detect_framework, _match_libraries


class FrontendEvidenceTests(unittest.TestCase):
    def test_vercel_style_inline_mention_is_not_svelte_runtime(self):
        html = (
            '<div id="__next">Vercel</div>'
            '<script>self.__next_f.push("Svelte-related content")</script>'
            '<script src="/_next/static/chunks/app.js"></script>'
        )
        scripts = ["https://vercel.com/_next/static/chunks/app.js"]
        libraries = {item["name"]: item for item in _match_libraries(html, scripts, {})}
        self.assertEqual(_detect_framework(html, {}, scripts)["name"], "Next.js")
        self.assertEqual(_detect_framework(html, {}, scripts)["confidence"], "high")
        self.assertEqual(libraries["Svelte"]["confidence"], "unknown")
        self.assertEqual(libraries["Svelte"]["evidence_source"], "inline_script")
        self.assertIn("Svelte", libraries["Svelte"]["evidence"][0])

    def test_page_copy_mention_is_unknown(self):
        html = "<main>We support Svelte and Vue projects.</main>"
        libraries = {item["name"]: item for item in _match_libraries(html, [], {})}
        self.assertEqual(libraries["Svelte"]["confidence"], "unknown")
        self.assertEqual(libraries["Svelte"]["evidence_source"], "page_text")
        self.assertEqual(_detect_framework(html, {}, [])["name"], "unknown")

    def test_real_sveltekit_entry_asset_is_high(self):
        scripts = ["https://site.example/_app/immutable/entry/start.abc123.js?token=not-evidence"]
        framework = _detect_framework("<main>App</main>", {}, scripts)
        libraries = {item["name"]: item for item in _match_libraries("<main>App</main>", scripts, {})}
        self.assertEqual(framework["name"], "SvelteKit")
        self.assertEqual(framework["confidence"], "high")
        self.assertEqual(libraries["Svelte"]["confidence"], "high")
        self.assertNotIn("token=", str(libraries["Svelte"]))

    def test_runtime_global_is_high_and_asset_keyword_only_medium(self):
        self.assertEqual(_match_libraries("", [], {"gsap": True})[0]["confidence"], "high")
        asset = _match_libraries("", ["https://cdn.example/gsap.min.js"], {})
        self.assertEqual(asset[0]["confidence"], "medium")
        self.assertEqual(asset[0]["evidence_source"], "script_url")

    def test_svelte_dom_marker_is_medium(self):
        html = '<main class="svelte-abc1234">Content</main>'
        framework = _detect_framework(html, {}, [])
        self.assertEqual(framework["name"], "Svelte")
        self.assertEqual(framework["confidence"], "medium")


if __name__ == "__main__":
    unittest.main()
