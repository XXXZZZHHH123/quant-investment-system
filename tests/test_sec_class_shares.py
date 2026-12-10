from datetime import date

import pytest

from qis.data.adapters.sec_research import extract_sec_cover_class_shares


def test_sec_cover_counts_preserve_context_and_reject_conflicts() -> None:
    # The two class values reflect Moog's 2024-08-08 filing cover.
    contexts = "".join(
        f'<xbrli:context id="{context}"><xbrli:entity>'
        f"<xbrli:identifier>{cik}</xbrli:identifier><xbrli:segment>"
        '<xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">'
        f"us-gaap:CommonClass{letter}Member</xbrldi:explicitMember>"
        "</xbrli:segment></xbrli:entity>"
        f"<xbrli:period><xbrli:instant>{instant}</xbrli:instant></xbrli:period></xbrli:context>"
        for context, cik, instant, letter in (
            ("A", "0000067887", "2024-07-19", "A"),
            ("B", "0000067887", "2024-07-19", "B"),
            ("A-later", "0000067887", "2024-08-19", "A"),
            ("A-other", "0000000001", "2024-07-19", "A"),
        )
    )
    facts = "".join(
        f'<dei:EntityCommonStockSharesOutstanding contextRef="{context}" unitRef="shares">'
        f"{value}</dei:EntityCommonStockSharesOutstanding>"
        for context, value in (
            ("A", 28765302),
            ("A", 28765302),
            ("B", 3225328),
            ("A-later", 3),
            ("A-other", 4),
        )
    )
    header = (
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:dei="http://xbrl.sec.gov/dei/2024">'
        '<xbrli:unit id="shares"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>'
    )

    def read_shares(extra_facts: str = "") -> dict[str, int]:
        return extract_sec_cover_class_shares(
            (header + contexts + facts + extra_facts + "</xbrli:xbrl>").encode(),
            cik="0000067887",
            observed_on=date(2024, 7, 19),
            class_members=("us-gaap:CommonClassAMember", "us-gaap:CommonClassBMember"),
        )

    assert read_shares() == {
        "us-gaap:CommonClassAMember": 28765302,
        "us-gaap:CommonClassBMember": 3225328,
    }
    conflict = (
        '<dei:EntityCommonStockSharesOutstanding contextRef="A" unitRef="shares">'
        "1</dei:EntityCommonStockSharesOutstanding>"
    )
    with pytest.raises(ValueError, match="conflicting SEC share counts"):
        read_shares(conflict)
