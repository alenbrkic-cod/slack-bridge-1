"""Links to this Möbius's own pages open from Slack."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bridge_core as core  # noqa: E402

ORIGIN = "https://mobius.example.com"


def test_a_link_to_a_moebius_page_gets_the_full_address():
  text = 'Done. [Open "Deck" →](/shell/?app=pages&intent=artifact:deck-1234)'
  assert core.absolute_links(text, ORIGIN + "/") == (
    f'Done. [Open "Deck" →]({ORIGIN}/shell/?app=pages&intent=artifact:deck-1234)')


def test_outside_links_and_code_stay_as_written():
  text = "\n".join([
    "[site](https://example.org/) and [rel](//cdn.example.com/x)",
    "`[inline](/shell/?app=1)` but [this](/shell/?app=2)",
    "```",
    "[fenced](/shell/?app=3)",
    "```",
  ])
  assert core.absolute_links(text, ORIGIN).split("\n") == [
    "[site](https://example.org/) and [rel](//cdn.example.com/x)",
    f"`[inline](/shell/?app=1)` but [this]({ORIGIN}/shell/?app=2)",
    "```",
    "[fenced](/shell/?app=3)",
    "```",
  ]


def test_without_an_origin_nothing_changes():
  text = "[Open](/shell/?app=8)"
  assert core.absolute_links(text, "") == text


def test_a_shorter_fence_inside_a_longer_one_stays_code():
  text = "````md\n```\n[Open](/shell/?app=1)\n````\n[Open](/shell/?app=2)"
  out = core.absolute_links(text, "https://m.example")
  assert "[Open](/shell/?app=1)" in out  # still inside the four-backtick fence
  assert "[Open](https://m.example/shell/?app=2)" in out


def test_a_fence_closes_only_on_its_own_character():
  text = "~~~\n```\n[Open](/shell/?app=1)\n~~~\n[Open](/shell/?app=2)"
  out = core.absolute_links(text, "https://m.example")
  assert "[Open](/shell/?app=1)" in out
  assert "[Open](https://m.example/shell/?app=2)" in out
