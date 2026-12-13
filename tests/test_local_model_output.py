"""What small local models actually send back: wrapped JSON, bare code blocks."""
import pytest

from apex.agents.core import Agent
from apex.agents.reviewer import ReviewerAgent
from apex.ai.jsonout import parse_object

read = ReviewerAgent.read_report


@pytest.mark.parametrize("raw, score, critical", [
    ('{"score": 92, "critical": [], "warnings": ["add a docstring"]}', 92, 0),
    ('<think>The script is fine.</think>\n```json\n{"score": 95, "critical": []}\n```', 95, 0),
    ('Here is my review:\n{"Score": "90/100", "Critical": [], "Warnings": []}\nThanks!', 90, 0),
    ('{"review": {"score": 88, "critical": [],}}', 88, 0),                 # nested, trailing comma
    ('{"score": 0-100, "critical": [], "warnings": []}', 80, 0),          # copied the template
    ('{"critical": [], "warnings": ["no tests"]}', 80, 0),                # no score at all
    ('{"critical": ["The token is printed to the log."]}', 60, 1),        # no score, a real issue
    ('{"score": 9, "critical": []}', 90, 0),                              # out of 10
    ('Score: 85. Looks good.', 85, 0),                                    # no JSON at all
    ('{"score": 70, "critical": "none"}', 70, 0),
])
def test_reviewer_reads_local_model_reports(raw, score, critical):
    report = read(raw)
    assert report["score"] == score and len(report["critical"]) == critical


def test_reviewer_gives_up_cleanly_on_nonsense():
    assert read("I like this code a lot.") is None


class Canned:
    last_model = "local"

    def __init__(self, text):
        self.text = text

    def complete(self, msgs, max_tokens=0):
        return self.text


def test_trivial_script_is_approved_by_a_chatty_local_reviewer():
    r = ReviewerAgent.__new__(ReviewerAgent)
    r.llm = Canned('<think>Simple and safe.</think> The code prints the date. {"score": "95", "critical": []}')
    r.name = "Reviewer"
    res = r.run({"code": "// main.py\nfrom datetime import date\nprint(date.today())"})
    assert res.verdict == "approved" and res.score == 95


@pytest.mark.parametrize("text, names", [
    ("```python\nfrom datetime import date\nprint(date.today())\n```", ["main.py"]),
    ("Run it with node:\n```js\nconsole.log(new Date())\n```", ["index.js"]),
    ("`date.py`:\n```python\nprint(1)\n```", ["date.py"]),
    ("Save as today.py:\n```python\nprint(1)\n```", ["today.py"]),
    ("**main.py**\n```python\nprint(1)\n```\n```bash\npython main.py\n```", ["main.py"]),  # the run line isn't a file
])
def test_coder_keeps_code_blocks_without_a_file_name(text, names):
    a = Agent.__new__(Agent)
    assert list(a._parse_files(text)) == names


def test_parse_object_prefers_the_report():
    text = 'Example: {"a": 1}\nReport: {"score": 80, "critical": []}'
    assert parse_object(text, want=("score", "critical")) == {"score": 80, "critical": []}
    assert parse_object("no json here") == {}
