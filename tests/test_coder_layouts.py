"""Every layout a model uses to name its files turns into files.

The overnight stick run asked for a single HTML page, and the Coder's 13,000-character answer
came back as zero files because the parser didn't know its layout. These are the layouts
local and online models actually use.
"""
import pytest

from apex.agents.core import Agent

FENCE = "```"


def parse(text: str) -> dict[str, str]:
    return Agent.__new__(Agent)._parse_files(text)


@pytest.mark.parametrize("text, expected", [
    # The name on the heading above, with numbering, backticks and a note in brackets.
    (f"Here is the solution.\n\n### 1. `index.html` (the page)\n{FENCE}html\n<p>hi</p>\n{FENCE}\n\n"
     f"### 2. `script.js`\n{FENCE}javascript\nlet n = 0;\n{FENCE}\n", ["index.html", "script.js"]),
    (f"**File:** `src/app.js`\n{FENCE}js\nconsole.log(1)\n{FENCE}", ["src/app.js"]),
    (f"**`main.py`**\n{FENCE}python\nprint(1)\n{FENCE}", ["main.py"]),
    (f"1) wordcount.py:\n{FENCE}python\nprint(1)\n{FENCE}", ["wordcount.py"]),
    # The name in the fence's info string.
    (f"{FENCE}python:cli.py\nprint(1)\n{FENCE}", ["cli.py"]),
    (f'{FENCE}python title="tools/count.py"\nprint(1)\n{FENCE}', ["tools/count.py"]),
    (f"{FENCE}index.html\n<p>x</p>\n{FENCE}", ["index.html"]),
    # Tags, tildes, and a longer fence around a README that has its own code block.
    ('<file path="app.py">\nprint(1)\n</file>\n<file path="test_app.py">\nassert True\n</file>',
     ["app.py", "test_app.py"]),
    ("~~~python\n# file: a.py\nprint(1)\n~~~", ["a.py"]),
    (f"````markdown\n# file: README.md\nRun:\n{FENCE}\npython a.py\n{FENCE}\n````\n{FENCE}python\n# file: a.py\nx = 1\n{FENCE}",
     ["README.md", "a.py"]),
    # Windows line endings.
    (f"{FENCE}python\r\n# file: win.py\r\nprint(1)\r\n{FENCE}\r\n", ["win.py"]),
])
def test_layouts_models_use(text, expected):
    assert sorted(parse(text)) == sorted(expected)


def test_a_sentence_that_mentions_a_file_does_not_name_the_block():
    text = f"This script reads its settings from config.json and then prints a greeting for you.\n{FENCE}python\nprint(1)\n{FENCE}"
    assert list(parse(text)) == ["main.py"]


def test_a_page_with_unnamed_html_css_and_js_blocks_keeps_all_three():
    text = (f"{FENCE}html\n<button>+</button>\n{FENCE}\n{FENCE}css\nbutton{{}}\n{FENCE}\n"
            f"{FENCE}javascript\nlet n=0\n{FENCE}")
    assert sorted(parse(text)) == ["index.html", "index.js", "style.css"]


def test_an_unclosed_last_block_is_kept_when_nothing_else_came_through():
    files = parse(f"Here it is:\n{FENCE}python\n# file: count.py\nimport sys\nprint(len(sys.argv))\n")
    assert list(files) == ["count.py"]
    assert "import sys" in files["count.py"]


@pytest.mark.parametrize("bad", ["/etc/passwd", "../outside.py", "https://x.io/a.js", "C:\\\\x.py"])
def test_names_outside_the_project_are_refused(bad):
    files = parse(f'<file path="{bad}">\nx = 1\n</file>')
    assert files == {} or all(not k.startswith(("/", "..")) and "://" not in k for k in files)


class _Seq:
    """A model that gives these answers in turn."""
    def __init__(self, answers):
        self.answers, self.prompts = list(answers), []

    def complete(self, msgs, max_tokens=0):
        self.prompts.append(msgs[-1]["content"])
        return self.answers.pop(0)


def test_coder_asks_again_when_its_answer_names_no_files():
    from apex.agents.coder import CoderAgent
    c = CoderAgent()
    c.llm = _Seq(["Here is the page, described in prose only.",
                  f"{FENCE}html\n<!-- file: index.html -->\n<button>+</button>\n{FENCE}"])
    res = c.run({"request": "a single HTML page with a counter", "name": "counter"})
    assert list(res.files) == ["index.html"]
    assert "could not be read as files" in c.llm.prompts[1]


def test_coder_does_not_ask_again_when_files_came_through():
    from apex.agents.coder import CoderAgent
    c = CoderAgent()
    c.llm = _Seq([f"{FENCE}python\n# file: main.py\nprint(1)\n{FENCE}\n{FENCE}python\n# file: test_main.py\nassert 1\n{FENCE}"])
    res = c.run({"request": "a script", "name": "s"})
    assert sorted(res.files) == ["main.py", "test_main.py"] and len(c.llm.prompts) == 1
