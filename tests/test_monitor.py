import os
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("CHAT_ID", "123")

import unittest
from bs4 import BeautifulSoup
import monitor


class MonitorFormattingTests(unittest.TestCase):
    def test_price_formatting(self):
        self.assertEqual(monitor.format_price("125 000 руб."), "125 000 ₽")
        self.assertEqual(monitor.format_price("1\u00a0999 ₽"), "1 999 ₽")
        self.assertEqual(monitor.format_price(""), "Цена не указана")

    def test_title_cleanup(self):
        self.assertEqual(
            monitor.clean_title("  iPhone 13 128GB | 35 000 ₽ В кредит "),
            "iPhone 13 128GB"
        )


class CrawlStateTests(unittest.TestCase):
    def test_root_rotation_keeps_pinned_and_rotates_rest(self):
        roots = [f"{monitor.BASE_URL}/catalog/c{i}/" for i in range(1, 9)]
        first, cursor = monitor.select_roots(roots, 0, limit=6)
        second, cursor2 = monitor.select_roots(roots, cursor, limit=6)
        self.assertEqual(first[:4], roots[:4])
        self.assertEqual(second[:4], roots[:4])
        self.assertNotEqual(first[4:], second[4:])
        self.assertNotEqual(cursor, cursor2)

    def test_discovery_persists_deep_pages_without_duplicate(self):
        state = monitor.default_crawl_state()
        roots = [f"{monitor.BASE_URL}/catalog/phones/"]
        deep = [f"{monitor.BASE_URL}/catalog/phones/apple/"]
        monitor.update_discovery(state, roots + deep)
        monitor.update_discovery(state, roots + deep)
        self.assertEqual(state["roots"], roots)
        self.assertEqual(state["queue"], deep)
        self.assertEqual(state["deep_pages"], deep)
        self.assertEqual(state["baseline_roots_remaining"], roots)
        self.assertEqual(state["baseline_deep_remaining"], deep)

    def test_already_scanned_deep_pages_are_not_requeued(self):
        state = monitor.default_crawl_state()
        deep = f"{monitor.BASE_URL}/catalog/phones/apple/"
        state["baseline_deep_seen"].append(deep)
        monitor.update_discovery(state, [deep])
        self.assertEqual(state["queue"], [])

    def test_baseline_seen_links_are_not_requeued(self):
        state = monitor.default_crawl_state()
        root = f"{monitor.BASE_URL}/catalog/phones/"
        deep = f"{monitor.BASE_URL}/catalog/phones/apple/"
        state["baseline_roots_seen"].append(root)
        state["baseline_deep_seen"].append(deep)
        monitor.update_discovery(state, [root, deep])
        self.assertEqual(state["baseline_roots_remaining"], [])
        self.assertEqual(state["baseline_deep_remaining"], [])

    def test_next_pagination_link_is_captured_and_classed_deep(self):
        soup = BeautifulSoup(
            '<a rel="next" href="?page=2">Next</a>'
            '<a href="?page=3">3</a>', "html.parser"
        )
        next_pages = monitor.pagination_links(soup, f"{monitor.BASE_URL}/catalog/phones/")
        expected = f"{monitor.BASE_URL}/catalog/phones/?page=2"
        self.assertEqual(next_pages, [expected])
        self.assertTrue(monitor.is_deep_page(expected))

    def test_inflight_pages_recover_to_durable_queue(self):
        state = monitor.default_crawl_state()
        root = f"{monitor.BASE_URL}/catalog/phones/"
        deep = f"{monitor.BASE_URL}/catalog/phones/apple/"
        state["inflight"] = [root, deep]
        recovered = monitor.recover_inflight(state)
        self.assertEqual(recovered, [root, deep])
        self.assertEqual(state["queue"], [root, deep])
        self.assertEqual(state["baseline_roots_remaining"], [root])
        self.assertEqual(state["baseline_deep_remaining"], [deep])
        self.assertEqual(state["inflight"], [])


if __name__ == "__main__":
    unittest.main()
