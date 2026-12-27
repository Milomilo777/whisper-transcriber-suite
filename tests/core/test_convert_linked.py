from core.convert import _parse_eaf


def test_linked_tier_inherits_only_times_and_handles_cycles():
    xml = """<ANNOTATION_DOCUMENT>
    <TIME_ORDER><TIME_SLOT TIME_SLOT_ID="s" TIME_VALUE="1250"/>
    <TIME_SLOT TIME_SLOT_ID="e" TIME_VALUE="3000"/></TIME_ORDER>
    <TIER TIER_ID="translation">
    <REF_ANNOTATION ANNOTATION_REF="b"><ANNOTATION_VALUE>می‌روم</ANNOTATION_VALUE></REF_ANNOTATION>
    <REF_ANNOTATION ANNOTATION_ID="b" ANNOTATION_REF="a"><ANNOTATION_VALUE>中文</ANNOTATION_VALUE></REF_ANNOTATION>
    <REF_ANNOTATION ANNOTATION_ID="c" ANNOTATION_REF="c"><ANNOTATION_VALUE>cycle</ANNOTATION_VALUE></REF_ANNOTATION>
    <REF_ANNOTATION ANNOTATION_REF="missing"><ANNOTATION_VALUE>orphan</ANNOTATION_VALUE></REF_ANNOTATION>
    </TIER><TIER PARTICIPANT="Sam">
    <ALIGNABLE_ANNOTATION ANNOTATION_ID="a" TIME_SLOT_REF1="s" TIME_SLOT_REF2="e">
    <ANNOTATION_VALUE>hello</ANNOTATION_VALUE></ALIGNABLE_ANNOTATION></TIER></ANNOTATION_DOCUMENT>"""
    assert _parse_eaf(xml, "test.eaf") == [
        dict(start=1.25, end=3, speaker=speaker, text=text)
        for speaker, text in [("translation", "می‌روم"), ("translation", "中文"), ("Sam", "hello")]
    ]
