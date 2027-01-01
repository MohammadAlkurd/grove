import json
import sys
import unittest

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from desktop.typeset import Typesetter

app = QCoreApplication.instance() or QCoreApplication(sys.argv)


class TypesetTest(unittest.TestCase):
    def typeset(self, *texts):
        typesetter, results, loop = Typesetter(), {}, QEventLoop()
        typesetter.done.connect(lambda key, raw: (results.__setitem__(key, json.loads(raw)), len(results) == len(texts) and loop.quit()))
        for key, text in enumerate(texts):
            typesetter.typeset(str(key), text)
        QTimer.singleShot(30000, loop.quit)
        loop.exec()
        typesetter.close()
        return [results.get(str(key)) for key in range(len(texts))]

    def test_formulas_become_svgs_and_text_stays(self):
        mixed, plain, money = self.typeset(
            r"Since \(\mathbb{Z}_n\) has $n$ classes, \[\sum_{k=1}^n k = \frac{n(n+1)}{2}\] and $\mathcal{A} \subseteq \mathfrak{g}$ — done.",
            "no math here",
            "it costs $5 and $10",
        )
        self.assertEqual([part["source"] for part in mixed][:4], ["Since ", r"\(\mathbb{Z}_n\)", " has ", "$n$"])
        formulas = [part for part in mixed if "svg" in part]
        self.assertEqual(len(formulas), 4)
        self.assertEqual([part["display"] for part in formulas], [False, False, True, False])
        for part in formulas:
            self.assertTrue(part["svg"].startswith("<svg") and "data-latex" not in part["svg"])
            self.assertGreater(part["w"], 0)
        self.assertEqual(plain, [])
        self.assertEqual(money, [])

    def test_labels_do_not_carry_over_between_texts(self):
        text = r"See \(\eqref{sum}\): \[\begin{equation}\label{sum} a+b \end{equation}\]"
        first, again = self.typeset(text, text)
        self.assertEqual(first, again)
        self.assertEqual(len([part for part in again if "svg" in part]), 2)

    def test_cached_formulas_follow_a_redeclared_operator(self):
        svg = lambda parts: [part["svg"] for part in parts if "svg" in part][-1]
        use = r"\(\rk x\)"
        rk, cached, rank, again = self.typeset(
            r"\(\DeclareMathOperator{\rk}{rk}\) " + use, use, r"\(\DeclareMathOperator{\rk}{rank}\) " + use, use)
        self.assertEqual(svg(cached), svg(rk))
        self.assertEqual(svg(again), svg(rank))
        self.assertNotEqual(svg(again), svg(rk))


if __name__ == "__main__":
    unittest.main()
