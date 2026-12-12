"""In a multi-tier interview, time order and XML order differ."""
from pathlib import Path
from xml.etree import ElementTree as ET

from core import convert
from core.writers import elan


def test_eaf_to_text_preserves_the_order_of_questions_and_answers(tmp_path):
    lines = ["Release it?", "No.", "Keep it?", "Yes."]
    segments = [{"start": i, "end": i + 1, "text": line} for i, line in enumerate(lines)]
    root = ET.fromstring(elan.write(segments))
    questions = root.find("TIER")
    assert questions is not None
    questions.set("TIER_ID", "interviewer")
    answers = ET.Element("TIER", {**questions.attrib, "TIER_ID": "guest"})
    root.insert(list(root).index(questions) + 1, answers)
    for turn in list(questions)[1::2]:
        questions.remove(turn)
        answers.append(turn)
    source = tmp_path / "interview.eaf"
    ET.ElementTree(root).write(source, encoding="utf-8", xml_declaration=True)

    result = Path(convert.convert_file(str(source), "txt"))

    assert result.read_text(encoding="utf-8-sig").splitlines() == lines
    assert [cue["start"] for cue in convert.parse_to_segments(str(source))] == [0, 1, 2, 3]
