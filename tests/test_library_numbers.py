"""The library's numbers and its shelf rules, as pure functions over every number a person can type.

A library number is ``2`` (a style shelf) or ``3`` (a country shelf), a two-digit shelf key
``11``..``66``, and a rank in the same bijective base 6 the house list counts in: rank 1 to 6 is a
short rank (the shelf's current top six), rank 7 and above a station's permanent number. The
parsing is checked over EVERY number up to five digits rather than a handful of examples, because
the defect worth catching is the one number nobody thought of.
"""

import itertools

import pytest

from soundtouch_zonemaster.domain.channellist import DIGITS, dialable, nth_number
from soundtouch_zonemaster.domain.library import (
    MAX_RANK_INDEX,
    SHELF_KEYS,
    LibraryNumber,
    Shelf,
    ShelfKind,
    ShelfOrder,
    country_numbering,
    fallback_direction,
    house_countries_without_number,
    is_library_number,
    is_short_rank,
    library_number_text,
    on_style_shelf,
    parse_library_number,
    reserved_for_the_library,
    shelf_sort_key,
)

pytestmark = pytest.mark.os_agnostic


def _every_number(max_digits: int) -> list[str]:
    return ["".join(p) for n in range(1, max_digits + 1) for p in itertools.product(DIGITS, repeat=n)]


def _code(n: int) -> str:
    """A distinct two-letter country code for the nth made-up country."""
    return f"{chr(65 + n // 26)}{chr(65 + n % 26)}"


ORDER = ShelfOrder(house_countries=("AT", "DE"), world_floor=50, country_floor=5)
FULLWIDTH_2111 = chr(0xFF12) + chr(0xFF11) * 3


class TestReservedNumbers:
    def test_exactly_the_numbers_of_four_or_more_digits_starting_with_2_or_3_are_reserved(self) -> None:
        numbers = _every_number(5)
        assert len(numbers) == 6 + 36 + 216 + 1296 + 7776
        for number in numbers:
            expected = len(number) >= 4 and number[0] in "23"
            assert reserved_for_the_library(number) is expected, number

    @pytest.mark.parametrize("number", ["2", "3", "21", "26", "36", "211", "266", "366"])
    def test_one_to_three_digits_starting_with_2_or_3_stay_house_numbers(self, number: str) -> None:
        """The pause after the last digit tells 21 from 2111, the way it tells 1 from 11."""
        assert not reserved_for_the_library(number)

    @pytest.mark.parametrize("text", ["", "2011", "2711", "2a11", " 2111", "2111 ", FULLWIDTH_2111])
    def test_a_number_no_key_can_press_is_not_reserved(self, text: str) -> None:
        assert not dialable(text)
        assert not reserved_for_the_library(text)


class TestParsing:
    def test_text_and_parse_are_inverses_over_every_shelf_and_the_first_ranks(self) -> None:
        for kind in ShelfKind:
            for key in SHELF_KEYS:
                for rank in range(1, 260):
                    shelf = Shelf(kind=kind, key=key)
                    text = library_number_text(shelf, rank)
                    assert parse_library_number(text) == LibraryNumber(shelf=shelf, rank_index=rank), text

    def test_every_reserved_number_up_to_five_digits_parses_and_nothing_else_does(self) -> None:
        for number in _every_number(5):
            parsed = parse_library_number(number)
            if not reserved_for_the_library(number):
                assert parsed is None, number
            else:
                assert parsed is not None, number
                assert library_number_text(parsed.shelf, parsed.rank_index) == number

    def test_a_reserved_number_is_exactly_one_written_as_a_library_number(self) -> None:
        """No reserved number is too short to name a rank: the house list keeps every shorter one."""
        for number in [*_every_number(6), "", "2a11", "2011", FULLWIDTH_2111]:
            assert is_library_number(number) is reserved_for_the_library(number), number

    @pytest.mark.parametrize("number", ["21", "211", "31", "366", "2", "3", "4111"])
    def test_a_number_that_names_no_rank_on_a_shelf_is_no_channel(self, number: str) -> None:
        assert parse_library_number(number) is None

    def test_every_rank_the_store_can_hold_parses_and_none_past_it(self) -> None:
        # rank_index is a 32-bit integer column on PostgreSQL: a rank past it can name no station,
        # and parsing it would hand the store a value its driver refuses mid-lookup.
        style_11 = Shelf(kind=ShelfKind.STYLE, key="11")
        largest = library_number_text(style_11, MAX_RANK_INDEX)
        assert parse_library_number(largest) == LibraryNumber(shelf=style_11, rank_index=MAX_RANK_INDEX)
        assert parse_library_number(library_number_text(style_11, MAX_RANK_INDEX + 1)) is None
        forty_digits = "211" + "6" * 37
        assert parse_library_number(forty_digits) is None
        assert is_library_number(forty_digits), "still written as a library number: no such channel, not a typo"

    @pytest.mark.parametrize("number", ["", "11", "2", "21", "211", "2711", "4111", "abc"])
    def test_a_number_not_written_as_a_library_number_is_none(self, number: str) -> None:
        assert not is_library_number(number)

    def test_the_short_ranks_and_the_first_permanent_number(self) -> None:
        style_11 = Shelf(kind=ShelfKind.STYLE, key="11")
        assert parse_library_number("2111") == LibraryNumber(shelf=style_11, rank_index=1)
        assert parse_library_number("2116") == LibraryNumber(shelf=style_11, rank_index=6)
        assert parse_library_number("21111") == LibraryNumber(shelf=style_11, rank_index=7)
        assert parse_library_number("36611") == LibraryNumber(
            shelf=Shelf(kind=ShelfKind.COUNTRY, key="66"), rank_index=7
        )

    def test_a_short_rank_is_one_to_six(self) -> None:
        shelf = Shelf(kind=ShelfKind.STYLE, key="11")
        ranks = (1, 6, 7, 43)
        assert [is_short_rank(LibraryNumber(shelf=shelf, rank_index=n)) for n in ranks] == [True, True, False, False]

    @pytest.mark.parametrize("key", ["", "1", "17", "71", "111", "ab"])
    def test_a_shelf_key_is_two_dialable_digits(self, key: str) -> None:
        with pytest.raises(ValueError, match="shelf key"):
            Shelf(kind=ShelfKind.STYLE, key=key)

    def test_a_rank_counts_from_one(self) -> None:
        with pytest.raises(ValueError, match="rank"):
            LibraryNumber(shelf=Shelf(kind=ShelfKind.STYLE, key="11"), rank_index=0)

    def test_the_shelf_keys_are_the_36_two_digit_numbers(self) -> None:
        assert tuple(nth_number(n) for n in range(7, 43)) == SHELF_KEYS


class TestShelfOrder:
    def test_own_countries_stand_on_a_style_shelf_from_the_country_floor(self) -> None:
        assert on_style_shelf(votes=5, country="AT", order=ORDER)
        assert not on_style_shelf(votes=4, country="AT", order=ORDER)

    def test_the_rest_of_the_world_needs_the_world_floor(self) -> None:
        assert on_style_shelf(votes=50, country="FR", order=ORDER)
        assert not on_style_shelf(votes=49, country="FR", order=ORDER)

    def test_own_countries_come_first_each_part_by_votes_then_id(self) -> None:
        rows = [("FR", 900, "c"), ("AT", 10, "b"), ("DE", 10, "a"), ("FR", 900, "a"), ("AT", 400, "z")]
        ordered = sorted(rows, key=lambda r: shelf_sort_key(country=r[0], votes=r[1], station_id=r[2], order=ORDER))
        assert ordered == [("AT", 400, "z"), ("DE", 10, "a"), ("AT", 10, "b"), ("FR", 900, "a"), ("FR", 900, "c")]


class TestCountryNumbering:
    def test_own_countries_first_then_by_count_then_by_code(self) -> None:
        counts = [("US", 900), ("FR", 300), ("DE", 20), ("GB", 300), ("AT", 5)]
        numbers = country_numbering(counts, house_countries=("AT", "DE"), given={})
        assert numbers == {"AT": "11", "DE": "12", "US": "13", "FR": "14", "GB": "15"}

    def test_a_given_number_is_kept_and_its_slot_is_not_handed_out_again(self) -> None:
        counts = [("US", 900), ("FR", 300), ("AT", 5)]
        numbers = country_numbering(counts, house_countries=("AT",), given={"FR": "11", "XX": "13"})
        assert numbers == {"FR": "11", "XX": "13", "AT": "12", "US": "14"}

    def test_an_own_country_without_stations_gets_no_number(self) -> None:
        assert country_numbering([("US", 1)], house_countries=("AT",), given={}) == {"US": "11"}

    def test_thirty_six_countries_all_get_a_number(self) -> None:
        counts = [(_code(n), 1000 - n) for n in range(36)]
        numbers = country_numbering(counts, house_countries=(), given={})
        assert sorted(numbers.values()) == sorted(SHELF_KEYS)

    def test_the_thirty_seventh_country_gets_none_and_the_smallest_is_the_one_left_out(self) -> None:
        counts = [(_code(n), 1000 - n) for n in range(37)]
        numbers = country_numbering(counts, house_countries=(), given={})
        assert len(numbers) == 36
        assert _code(36) not in numbers
        assert (numbers[_code(0)], numbers[_code(35)]) == ("11", "66")

    def test_an_own_country_beats_a_bigger_one_for_the_last_free_slot(self) -> None:
        given = {_code(n + 100): key for n, key in enumerate(SHELF_KEYS[:35])}
        numbers = country_numbering([("US", 9000), ("AT", 5)], house_countries=("AT",), given=given)
        assert numbers["AT"] == "66"
        assert "US" not in numbers


class TestHouseCountriesWithoutNumber:
    """Which configured house countries end up with no country number: the ones the log must name.

    Read off the numbering itself, so the log can never disagree with what the house was given.
    """

    COUNTS = (("GB", 40), ("AT", 3), ("DE", 9))

    @staticmethod
    def _missing(
        counts: tuple[tuple[str, int], ...], *, house_countries: tuple[str, ...], given: dict[str, str] | None = None
    ) -> tuple[str, ...]:
        numbering = country_numbering(counts, house_countries=house_countries, given=given or {})
        return house_countries_without_number(numbering, house_countries=house_countries)

    def test_a_code_the_data_spells_otherwise_is_named(self) -> None:
        assert self._missing(self.COUNTS, house_countries=("UK",)) == ("UK",)

    def test_only_the_country_without_a_number_is_named_in_house_order(self) -> None:
        counts = (*self.COUNTS, ("YY", 1))
        assert self._missing(counts, house_countries=("ZZ", "AT", "XX")) == ("ZZ", "XX")

    def test_no_house_countries_names_none(self) -> None:
        assert self._missing(self.COUNTS, house_countries=()) == ()

    def test_every_house_country_that_got_a_number_names_none(self) -> None:
        assert self._missing(self.COUNTS, house_countries=("AT", "DE", "GB")) == ()

    def test_a_house_country_with_stations_but_no_free_key_is_named(self) -> None:
        """All 36 keys given before the country joined the list: it has stations and still no number."""
        given = {_code(n + 100): key for n, key in enumerate(SHELF_KEYS)}
        counts = (("LU", 12), ("AT", 3))
        assert self._missing(counts, house_countries=("LU", "XX"), given=given) == ("LU", "XX")

    def test_a_house_country_numbered_on_an_earlier_night_is_not_named_tonight(self) -> None:
        given = {_code(n + 100): key for n, key in enumerate(SHELF_KEYS[:35])} | {"AT": SHELF_KEYS[35]}
        assert self._missing((("DE", 9),), house_countries=("AT", "DE"), given=given) == ("DE",)

    def test_the_names_are_exactly_the_house_countries_the_numbering_left_out(self) -> None:
        """A count of 0 is whatever the numbering made of it: the line follows the numbering, not the count."""
        counts = (("AT", 0), ("DE", 2))
        numbering = country_numbering(counts, house_countries=("AT", "DE", "XX"), given={})
        missing = house_countries_without_number(numbering, house_countries=("AT", "DE", "XX"))
        assert missing == tuple(code for code in ("AT", "DE", "XX") if code not in numbering)
        assert "XX" in missing


@pytest.mark.parametrize(("steps", "direction"), [(-1, -1), (-3, -1), (1, 1), (4, 1), (0, 1)])
def test_a_fallback_goes_the_way_the_step_went_and_forwards_otherwise(steps: int, direction: int) -> None:
    """Backlog rank 267: a previous passes a silent station backwards; a next and a dial go on."""
    assert fallback_direction(steps) == direction
