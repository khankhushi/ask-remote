import unittest

from tests import helpers  # noqa: F401
import daily

BODY = r"""\section{Experience}
  \resumeItemListStart
    \resumeItem{Rebuilt the checkout in React}
    \resumeItem{Fixed accessibility issues across the site}
    \resumeItem{Ran the team's Docker setup}
  \resumeItemListEnd
\section{Skills}
 \begin{itemize}[leftmargin=0.15in, label={}]
    \small{\item{
     \textbf{Frontend}{: React, CSS} \\
     \textbf{Tools}{: Git, Docker}
    }}
 \end{itemize}
"""


class ReorderTest(unittest.TestCase):
    def setUp(self):
        self.kws = daily.jd_keywords("We need someone strong on accessibility and Docker.")

    def test_bullets_move_up_and_keep_wording(self):
        out = daily.reorder_items(BODY, self.kws)
        items = [l.strip() for l in out.splitlines() if "resumeItem{" in l]
        self.assertEqual(items[2], r"\resumeItem{Rebuilt the checkout in React}")
        self.assertEqual(
            sorted(items), sorted(l.strip() for l in BODY.splitlines() if "resumeItem{" in l)
        )

    def test_skills_move_up(self):
        out = daily.reorder_skills(BODY, self.kws)
        rows = [l.strip() for l in out.splitlines() if l.strip().startswith(r"\textbf")]
        self.assertTrue(rows[0].startswith(r"\textbf{Tools}"))
        self.assertTrue(rows[0].endswith("\\\\"))
        self.assertFalse(rows[1].endswith("\\\\"))

    def test_missing_keywords(self):
        kws = daily.jd_keywords("React, GraphQL and accessibility")
        have, missing = daily.keyword_report(BODY, kws)
        self.assertIn("react", have)
        self.assertIn("graphql", missing)


class TemplateTest(unittest.TestCase):
    def test_example_template_splits(self):
        head, body = daily.template_parts()
        self.assertIn(r"\documentclass", head)
        self.assertTrue(body.startswith(daily.BODY_MARKER))


if __name__ == "__main__":
    unittest.main()
