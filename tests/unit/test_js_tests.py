"""Vitest tests found in a TS/JS test file with no TypeScript toolchain (the web-tests design, 2026-10-27)."""

from __future__ import annotations

import pytest

from airlie.story.js_tests import JsParseError, js_tests
from airlie.tools.scope import is_js_test, is_test_file

SPEC = """import { describe, it, expect } from "vitest";
import { mount } from "@vue/test-utils";
// it("a comment is no test", () => {})
const note = "it('a string is no test either')";

describe("Wiki screen", () => {
  it("lists the topics", async () => {
    const w = mount(Wiki, { props: { pages: [{ slug: "a)b" }] } });
    expect(w.text()).toContain("build-spec");
  });

  describe('a page', () => {
    test(`renders its title`, () => {
      expect(1).toBe(1);
    });
    it.skip("waits for search", () => {
      console.log("{ not a brace }");
    });
  });
});

test("top level", () => { expect.assertions(0); });
"""


def test_a_test_file_is_a_pytest_module_or_a_js_test_file() -> None:
    for path in ("web/src/Wiki.test.ts", "web/src/a.spec.ts", "web/x.test.js", "web/c.spec.tsx"):
        assert is_js_test(path) and is_test_file(path), path
    assert is_test_file("tests/unit/test_a.py") and not is_js_test("tests/unit/test_a.py")
    for path in (
        "web/src/Wiki.vue",
        "web/src/test.ts",
        "web/src/a.test.ts.map",
        "web/node_modules/x/a.test.ts",
    ):
        assert not is_test_file(path), path


def test_vitest_tests_are_found_with_their_describe_names_and_whether_they_expect() -> None:
    found = js_tests(SPEC)
    assert [t.name for t in found] == [
        "Wiki screen > lists the topics",
        "Wiki screen > a page > renders its title",
        "Wiki screen > a page > waits for search",
        "top level",
    ]
    assert [t.asserts for t in found] == [True, True, False, True]
    assert found[0].source.startswith('it("lists the topics"') and found[0].source.endswith("})")


def test_a_title_that_is_not_a_literal_or_a_file_that_does_not_close_is_a_parse_error() -> None:
    with pytest.raises(JsParseError, match="line 1: the title of it\\(\\) is not a literal string"):
        js_tests("it(name, () => { expect(1).toBe(1) })")
    with pytest.raises(JsParseError, match="line 1: the title of test\\(\\) is not a literal string"):
        js_tests("test(`a ${x}`, () => {})")
    with pytest.raises(JsParseError, match="unbalanced"):
        js_tests('it("open", () => { expect(1)')
