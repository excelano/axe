#!/usr/bin/env python3
# Author: David M. Anderson
# Built with AI assistance (Claude, Anthropic)
"""Tests for cleave's HTML mode. Run: python3 cli/test_cleave.py"""
import base64
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parent
CLEAVE = CLI / "cleave.py"
FIXTURE = CLI / "fixtures" / "standalone"


def cleave(*args, cwd=None):
    env = dict(os.environ, AXE_ROOT="/nonexistent")   # HTML mode needs no Axe tree
    return subprocess.run([sys.executable, str(CLEAVE), *map(str, args)],
                          capture_output=True, text=True, env=env, cwd=cwd)


def data_payload(uri):
    return base64.b64decode(uri.split(",", 1)[1]).decode("utf-8")


class HtmlMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.out = cls.tmp / "page.out.html"
        cls.result = cleave(FIXTURE / "page.html", cls.out, "--root", FIXTURE)
        cls.html = cls.out.read_text(encoding="utf-8") if cls.out.exists() else ""

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_succeeds_without_axe_tree(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)

    def test_stylesheet_link_becomes_style_with_media(self):
        self.assertNotIn('href="css/page.css"', self.html)
        self.assertRegex(self.html, r'<style media="screen">')

    def test_import_chain_flattened_in_order_and_media_wrapped(self):
        nested = self.html.index(".nested")
        base = self.html.index(".base")
        page = self.html.index(".page")
        self.assertLess(nested, base)
        self.assertLess(base, page)
        self.assertRegex(self.html, r"@media screen \{[^}]*\.nested")
        self.assertNotIn("@import url('base.css')", self.html)

    def test_remote_import_hoisted_above_rules(self):
        remote = self.html.index("@import url('https://fonts.example.invalid/")
        self.assertLess(remote, self.html.index(".nested"))
        style_start = self.html.rindex("<style", 0, remote)
        self.assertNotIn("{", self.html[style_start:remote].split(">", 1)[1])

    def test_css_urls_become_unquoted_data_uris(self):
        self.assertIn("url(data:font/woff2;base64,", self.html)
        self.assertIn("url(data:image/svg+xml;base64,", self.html)
        self.assertNotIn('url("data:', self.html)
        self.assertNotIn("url('data:", self.html)

    def test_style_attribute_rewritten_and_intact(self):
        m = re.search(r'<div id="styled" style="([^"]*)"', self.html)
        self.assertIsNotNone(m)
        self.assertIn("url(data:image/png;base64,", m.group(1))
        self.assertIn("color: red", m.group(1))

    def test_inline_style_block_rewritten(self):
        self.assertRegex(self.html, r"\.hero \{ background: url\(data:image/png;base64,")

    def test_scripts_become_data_sources_keeping_attributes(self):
        srcs = re.findall(r'<script([^>]*)src="(data:text/javascript;base64,[^"]+)"([^>]*)>', self.html)
        bodies = [data_payload(s[1]) for s in srcs]
        self.assertEqual(len(srcs), 3)
        self.assertIn("window.LIB", bodies[0])
        self.assertIn("report:", bodies[1])
        self.assertIn("</script>", bodies[2])           # carried safely as base64
        self.assertIn("defer", srcs[0][0] + srcs[0][2])
        self.assertIn('data-role="report"', srcs[1][0] + srcs[1][2])

    def test_remote_references_left_in_place(self):
        self.assertIn('src="https://cdn.example.invalid/remote.js"', self.html)
        self.assertIn('href="https://cdn.example.invalid/remote.css"', self.html)
        self.assertIn('src="https://cdn.example.invalid/remote-img.png"', self.html)
        self.assertIn("https://cdn.example.invalid/remote.js", self.result.stderr)

    def test_images_and_icons_inlined(self):
        self.assertRegex(self.html, r'<img id="plain" src="data:image/svg\+xml;base64,')
        self.assertRegex(self.html, r'<link rel="icon" href="data:image/svg\+xml;base64,')
        self.assertRegex(self.html, r'<link rel="apple-touch-icon" href="data:image/png;base64,')

    def test_root_relative_resolved_with_root(self):
        self.assertIn(".extra", self.html)
        self.assertNotIn('href="/css/extra.css"', self.html)

    def test_local_srcset_dropped_and_reported(self):
        tag = re.search(r'<img id="responsive"[^>]*>', self.html).group(0)
        self.assertNotIn("srcset", tag)
        self.assertNotIn("sizes", tag)
        self.assertIn("srcset", self.result.stderr)

    def test_local_picture_source_removed_remote_kept(self):
        self.assertNotIn('<source srcset="img/dot.png"', self.html)
        self.assertIn('<source srcset="https://cdn.example.invalid/remote.png"', self.html)
        self.assertIn("remote, left in place: https://cdn.example.invalid/remote.png", self.result.stderr)

    def test_leftover_local_reference_reported(self):
        self.assertIn('poster="img/dot.png"', self.html)
        self.assertIn("poster", self.result.stderr)

    def test_navigation_and_comments_untouched(self):
        self.assertIn('<a href="other.html">', self.html)
        self.assertIn('<!-- <link rel="stylesheet" href="css/missing.css"> -->', self.html)

    def test_inlined_files_listed_with_sizes(self):
        for name in ("page.html", "css/page.css", "css/nested.css", "js/data.js", "img/dot.png"):
            self.assertRegex(self.result.stderr, re.escape(name) + r".*\d+ (B|KB)")

    def test_summary_says_not_fully_self_contained(self):
        self.assertIn("not fully self-contained", self.result.stdout)


class HtmlModeRules(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_default_output_name(self):
        site = self.tmp / "site"
        shutil.copytree(FIXTURE, site)
        run = cleave(site / "page.html", "--root", site)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue((site / "page.standalone.html").is_file())

    def test_output_equal_to_input_refused(self):
        site = self.tmp / "site"
        shutil.copytree(FIXTURE, site)
        before = (site / "page.html").read_bytes()
        run = cleave(site / "page.html", site / "page.html")
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual((site / "page.html").read_bytes(), before)

    def test_root_relative_reported_without_root(self):
        run = cleave(FIXTURE / "page.html", self.tmp / "out.html")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("/css/extra.css", run.stderr)
        self.assertIn('href="/css/extra.css"', (self.tmp / "out.html").read_text())

    def test_strict_fails_on_warnings(self):
        run = cleave(FIXTURE / "page.html", self.tmp / "out.html", "--root", FIXTURE, "--strict")
        self.assertNotEqual(run.returncode, 0)

    def test_base_href_refused(self):
        run = cleave(FIXTURE / "base.html", self.tmp / "out.html")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("<base", run.stderr)

    def test_import_cycle_refused(self):
        run = cleave(FIXTURE / "cycle.html", self.tmp / "out.html")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("cycle-a.css", run.stderr)

    def test_closing_style_tag_refused(self):
        run = cleave(FIXTURE / "closing.html", self.tmp / "out.html")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("closing.css", run.stderr)

    def test_viewer_options_ignored_with_note(self):
        run = cleave(FIXTURE / "page.html", self.tmp / "out.html", "--root", FIXTURE, "--slides")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Note:", run.stderr)

    def test_version_is_the_one_stamped_on_axe(self):
        stamp = re.search(r'--axe-version: "([^"]*)"', (CLI.parent / "axe.css").read_text()).group(1)
        env = dict(os.environ, AXE_ROOT=str(CLI.parent))
        for option in ("-V", "--version"):
            run = subprocess.run([sys.executable, str(CLEAVE), option],
                                 capture_output=True, text=True, env=env)
            self.assertEqual((run.returncode, run.stdout), (0, f"cleave {stamp}\n"))


if __name__ == "__main__":
    unittest.main()
