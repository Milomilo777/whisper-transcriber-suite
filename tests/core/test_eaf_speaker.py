from core import convert
from core.writers import elan


def test_eaf_speaker():
    xml = elan.write([dict(start=1, end=2, text="中文")])
    for participant, expected in [(" سارا‌جان ", "سارا‌جان"), (" ", "讲者")]:
        source = xml.replace('TIER_ID="default"', f'TIER_ID="讲者" PARTICIPANT="{participant}"')
        assert convert._parse_eaf(source, "")[0]["speaker"] == expected
    assert "speaker" not in convert._parse_eaf(xml, "")[0]
