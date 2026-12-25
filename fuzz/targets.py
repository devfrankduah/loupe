"""What each fuzz target runs: the properties tests/test_fuzz.py checks, with a fuzzer choosing the examples."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from tests import test_fuzz

# Takes the fuzzer's bytes and raises when a property doesn't hold.
Target = Callable[[bytes], object]


def one_of(*properties: Callable[..., None]) -> Target:
    """A target that gives the bytes to one of properties, which the first byte picks, for Hypothesis to make an
    example of."""

    def run(data: bytes) -> object:
        test: Any = properties[data[0] % len(properties) if data else 0]
        return test.hypothesis.fuzz_one_input(data[1:])

    return run


TARGETS: Final[dict[str, Target]] = {
    "html": one_of(test_fuzz.test_the_markup_scan_reads_any_html_and_gives_the_same_answer_twice),
    "css": one_of(
        test_fuzz.test_any_stylesheet_is_applied_without_crashing,
        test_fuzz.test_the_rule_index_never_changes_what_the_check_finds,
        test_fuzz.test_a_value_the_check_cant_read_never_gives_a_confident_wrong_answer,
        test_fuzz.test_a_style_attribute_and_a_rule_for_its_element_agree,
        test_fuzz.test_a_declaration_list_reads_as_trimmed_lowercase_names_and_values,
        test_fuzz.test_a_selector_list_splits_into_trimmed_selectors,
        test_fuzz.test_a_media_query_holds_or_doesnt_or_cant_be_told,
    ),
    "strip": one_of(
        test_fuzz.test_strip_leaves_no_copy_of_what_it_says_it_took_out,
        test_fuzz.test_strip_with_invisible_text_taken_out_first_leaves_none,
        test_fuzz.test_taking_invisible_text_out_leaves_none_and_counts_it,
    ),
}
