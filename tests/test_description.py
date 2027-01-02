"""Tests for Nyaa Markdown description extraction, caching, and Pango markup rendering."""
import unittest
from unittest.mock import patch

from anime.services.sources import nyaa
from anime.ui.markdown_markup import markdown_to_pango

try:
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk
    HAS_GTK = bool(Gtk.init_check())
except (ImportError, ValueError, RuntimeError):
    HAS_GTK = False


SAMPLE_VIEW_HTML = '''
<html><body>
<h3 class="panel-title">[Seicher] Houseki no Kuni - v2 [BD 1080p FLAC][Multi-Subs]</h3>
<div class="col-md-1">Date:</div><div class="col-md-5">2021-05-05 12:00</div>
<div class="col-md-1">File size:</div><div class="col-md-5">26.3 GiB</div>
<a href="magnet:?xt=urn:btih:abc123">Magnet</a>
<a href="/download/1381768.torrent">Download</a>
<div markdown-text id="torrent-description"># Release Notes&#10;&#10;Check [comparison](https://slow.pics/c/NI8zWXoP) &amp; enjoy!&#10;&#10;* **Video:** x264 1080p&#10;* *Audio:* FLAC&#10;&#10;| role | staff |&#10;| --- | --- |&#10;| TL | Seicher |&#10;&#10;---&#10;![shot](https://example.com/a.png)&#10;```&#10;line &lt;1&gt;&#10;```</div>
</body></html>
'''


class NyaaDescriptionTests(unittest.TestCase):
    def setUp(self):
        nyaa._DESCRIPTION_CACHE.clear()

    def test_fetch_view_and_description_extract_and_cache_markdown(self):
        with patch.object(nyaa, '_fetch_html', return_value=SAMPLE_VIEW_HTML) as mock_fetch:
            item = nyaa.fetch_view('https://nyaa.si/view/1381768')
            self.assertIn('# Release Notes', item.description)
            self.assertIn('Check [comparison](https://slow.pics/c/NI8zWXoP) & enjoy!', item.description)
            self.assertIn('```', item.description)

            cached = nyaa.fetch_description('https://nyaa.si/download/1381768.torrent')
            self.assertEqual(cached, item.description)
            mock_fetch.assert_called_once_with('https://nyaa.si/view/1381768')

    def test_markdown_to_pango_converts_common_elements_safely(self):
        md = (
            '# Title & More\n\n'
            'Visit [Nyaa](https://nyaa.si/view/1?a=1&b=2) or https://example.org/x_y.\n'
            '* **Bold** and *italic* and `code <tag>`\n'
            '~~old~~\n'
            '> quote\n'
            '---\n'
            '| role | staff |\n'
            '| --- | --- |\n'
            '| TL | Foo |\n'
            '![preview](https://example.com/p.png)\n'
            '```\n'
            'raw <xml> & stuff\n'
            '```'
        )
        markup = markdown_to_pango(md)
        self.assertIn('<span weight="bold" size="xx-large">Title &amp; More</span>', markup)
        self.assertIn('<a href="https://nyaa.si/view/1?a=1&amp;b=2">Nyaa</a>', markup)
        self.assertIn('<a href="https://example.org/x_y">https://example.org/x_y</a>', markup)
        self.assertIn('• <b>Bold</b> and <i>italic</i> and <tt>code &lt;tag&gt;</tt>', markup)
        self.assertIn('<s>old</s>', markup)
        self.assertIn('│ quote', markup)
        self.assertIn('────────────────────────', markup)
        self.assertIn('<a href="https://example.com/p.png">🖼 preview</a>', markup)
        self.assertIn('<tt>raw &lt;xml&gt; &amp; stuff</tt>', markup)
        self.assertNotIn('\x00', markup)

        if HAS_GTK:
            label = Gtk.Label()
            label.set_markup(markup)
            plain = label.get_text()
            self.assertIn('Title & More', plain)
            self.assertIn('Bold and italic', plain)

    def test_real_style_description_parses_cleanly_in_gtk_label(self):
        if not HAS_GTK:
            self.skipTest('GTK not available')
        parser = nyaa._ViewParser()
        parser.feed(SAMPLE_VIEW_HTML)
        markup = markdown_to_pango(parser.row['description'])
        label = Gtk.Label()
        label.set_markup(markup)
        self.assertIn('Release Notes', label.get_text())
        self.assertIn('comparison', label.get_text())


if __name__ == '__main__':
    unittest.main()
