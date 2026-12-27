"""Checks for the model's constrained request description, independent of answer text."""
import json
import unittest

from desktop.intent import Intent, IntentResolver, classification_text


def result(**values):
    return json.dumps({"preferences": [], "records": "none", "noteLookup": "none", "web": "none",
                       "document": "none", **values})


class IntentTest(unittest.TestCase):
    def resolve(self, text, *responses, mode="normal", resolver=None, pdf_creator=False, services=()):
        self.calls = []
        outcome = []

        def ask(prompt, complete, schema):
            reply = responses[len(self.calls)]
            self.calls.append((prompt, schema))
            if isinstance(reply, tuple):
                complete(*reply)
            else:
                complete(reply, "")

        (resolver or IntentResolver()).resolve(text, mode, ask, lambda *args: outcome.append(args),
                                               pdf_creator=pdf_creator, services=services)
        self.assertEqual(len(outcome), 1)
        intent, self.error = outcome[0]
        return intent

    def test_only_configured_services_can_be_assigned(self):
        services = {"gallery": ["find_images"], "weather": ["forecast"]}
        invalid = result(services=["unlisted"])
        reply = result(services=["gallery"], document="read")
        intent = self.resolve("Use a diagram for this chapter.", invalid, reply, services=services)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(intent.services, ("gallery",))
        self.assertEqual(intent.roles, ("document reader", "service operator"))
        self.assertTrue(intent.needs_tools)
        self.assertTrue(self.resolve("Check this", invalid, invalid).clarification)
        self.assertNotIn("services", self.calls[0][1]["properties"])

    def test_preference_target_does_not_set_the_active_mode(self):
        for mode in ("normal", "teach", "guide"):
            intent = self.resolve("Make this my usual style here.",
                                  result(preferences=[{"scope": "current", "action": "add"}]), mode=mode)
            self.assertEqual(intent.scopes, (mode,))
            named = self.resolve("Remmber I prefr examples in Guied.",
                                 result(preferences=[{"scope": "guide", "action": "add"}]), mode=mode)
            self.assertEqual(named.scopes, ("guide",))
            self.assertTrue(named.writable)

    def test_independent_records_and_preferences(self):
        question = "Start over in Guide mode, keep it short in all chats, and make a lab notebook."
        intent = self.resolve(question, result(preferences=[{"scope": "guide", "action": "clear"},
                                                            {"scope": "all", "action": "add"}], records="write"))
        self.assertEqual(intent.scopes, ("guide", "all"))
        self.assertEqual(intent.records, "write")
        self.assertTrue(intent.writable)
        self.assertFalse(self.resolve("Where did I keep my data?", result(noteLookup="read")).writable)

    def test_scopes_and_operations_come_from_the_classifier(self):
        for question in ("Clear the shared preference and always give hints in Normal",
                         "Wipe my defalts. Nromal should nudge me from now on."):
            intent = self.resolve(question, result(preferences=[{"scope": "all", "action": "clear"},
                                                                 {"scope": "normal", "action": "add"}]))
            self.assertEqual(intent.pin_actions, (("all", "clear"), ("normal", "add")))
            self.assertEqual(intent.scopes, ("all", "normal"))
            self.assertTrue(intent.writable)

    def test_delivery_only_applies_to_turns_with_the_creator(self):
        self.assertEqual(self.resolve("Help me study this.", result()), Intent())
        self.assertNotIn("delivery", self.calls[0][1]["properties"])
        cases = [
            ("Give me a hint.", Intent()),
            ("Make a printable handout.", Intent(delivery="file")),
            ("Write a quiz and explain here.", Intent(delivery="file_and_chat")),
            ("Make a handout and file my grade.", Intent(delivery="file", records="write",
                                                        record_request="file my grade.")),
            ("Do not save my grade. Give me the handout.", Intent(delivery="file", records="cancel")),
        ]
        for question, expected in cases:
            with self.subTest(question=question):
                reply = result(delivery=expected.delivery, records=expected.records,
                               noteLookup="read" if expected.note_lookup else "none",
                               recordRequests=expected.record_request.splitlines())
                actual = self.resolve(question, reply, pdf_creator=True)
                self.assertEqual(actual, expected)
                self.assertIn("delivery", self.calls[0][1]["required"])

    def test_unused_export_excerpts_cannot_block_reading_or_request_a_write(self):
        question = "Where do my lab notes say the spare thermometer goes?"
        for records, note_lookup in (("none", True), ("none", False), ("cancel", False), ("cancel", True)):
            with self.subTest(records=records, note_lookup=note_lookup):
                reply = result(delivery="none", records=records,
                               noteLookup="read" if note_lookup else "none", recordRequests=[question])
                intent = self.resolve(question, reply, pdf_creator=True)
                self.assertEqual(intent, Intent(records=records, note_lookup=note_lookup))
                self.assertFalse(intent.writable)
                self.assertEqual(len(self.calls), 1)

    def test_record_selection_restores_quoted_data_and_rejects_invented_instructions(self):
        text = 'Make a quiz from mechanics.pdf and ammend “Orbital speed” to “7 km/s”.'
        reply = result(delivery="file", records="write", recordRequests=["ammend [quoted data] to [quoted data]."])
        intent = self.resolve(text, reply, pdf_creator=True)
        self.assertEqual(intent.record_request, 'ammend “Orbital speed” to “7 km/s”.')
        invalid = result(delivery="file", records="write", recordRequests=["Delete my notes"])
        self.assertFalse(self.resolve(text, invalid, invalid, pdf_creator=True).writable)

    def test_record_instructions_on_both_sides_of_a_file_request(self):
        text = 'Make a folder called “Lab”. Export a PDF. Save “14 °C” there.'
        first, last = "Make a folder called [quoted data].", "Save [quoted data] there."
        reply = result(delivery="file", records="write", recordRequests=[first, last])
        intent = self.resolve(text, reply, pdf_creator=True)
        self.assertEqual(intent.record_request, 'Make a folder called “Lab”.\nSave “14 °C” there.')
        for selections in ([last, first], [first, first], [first, "folder called [quoted data]."]):
            invalid = result(delivery="file", records="write", recordRequests=selections)
            self.assertFalse(self.resolve(text, invalid, invalid, pdf_creator=True).writable)

    def test_cancellation_does_not_suppress_other_actions(self):
        intent = self.resolve("Dnot svae it. Sumarise pgs. 5 through 7 and chek online.",
                              result(records="cancel", web="search", document="read"))
        self.assertEqual(intent, Intent(records="cancel", web=True, read=True, ranges=((5, 7),)))
        self.assertFalse(intent.writable)
        self.assertFalse(Intent(scopes=("guide",), records="cancel").writable)

    def test_note_lookup_is_independent_of_storage_cancellation(self):
        intent = self.resolve("Don't save anything; look up my note about the lab.",
                              result(records="cancel", noteLookup="read"))
        self.assertEqual(intent, Intent(records="cancel", note_lookup=True))
        self.assertIn("memory reader", intent.roles)
        self.assertFalse(intent.writable)

    def test_physical_bounds_and_gaps_come_from_the_learner(self):
        for text, expected in [
            ("Use p. 8 through p. 11", ((8, 11),)),
            ("Use pp.8–11 and p.14", ((8, 11), (14, 14))),
            ("Outline pgs 13–15", ((13, 15),)),
            ("Condense pp. 2, 5-7 and 9", ((2, 2), (5, 7), (9, 9))),
            ("Start at page 7 to page 4", ((7, 4),)),
            ("Use pages 1, 2 and 3 for 4 questions", ((1, 3),)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.resolve(text, result(document="read")).ranges, expected)
                self.assertNotIn("pages", self.calls[0][1]["properties"])

    def test_chapter_numbers_are_not_page_options(self):
        intent = self.resolve("Outline chapter 4 of the textbook.", result(document="read"))
        self.assertTrue(intent.read)
        self.assertFalse(intent.ranges)
        self.assertNotIn("pages", self.calls[0][1]["properties"])

    def test_only_literal_ranges_can_be_selected(self):
        text = "Smmarize paegs 5 to 7 in 3 points. Quoted example: ‘pages 8–11’."
        intent = self.resolve(text, result(document="4 to 6"), result(document="5 to 7"))
        self.assertEqual(intent.ranges, ((5, 7),))
        self.assertEqual(self.calls[0][1]["properties"]["document"]["enum"], ["none", "read", "whole", "5 to 7", "3"])
        self.assertEqual(len(self.calls), 2)
        invalid = result(document="5 to 8")
        self.assertTrue(self.resolve(text, invalid, invalid).clarification)

    def test_arithmetic_does_not_require_a_separate_page_decision(self):
        intent = self.resolve("A shop sold 35 percent of 80 books. How many?", result())
        self.assertEqual(intent, Intent())
        self.assertNotIn("pages", self.calls[0][1]["properties"])
        self.assertEqual(len(self.calls), 1)

    def test_only_the_disposable_copy_hides_literals(self):
        text = ('Translate "save it" and `clear Guide`. Compare web.search, my_book.pdf, '
                "https://example.org/p/12 and ‘search online’.")
        masked = classification_text(text)
        for literal in ("save it", "clear Guide", "web.search", "my_book", "example.org", "12", "search online"):
            self.assertNotIn(literal, masked)
        self.assertIn("Translate", masked)
        self.assertEqual(self.resolve(text, result()), Intent())
        self.assertEqual(self.calls[0][0], masked)

    def test_invalid_decisions_retry_once_then_abstain(self):
        for reply in ("", "[]", "null", "{}", '{"records":"write",' + result()[1:],
                      result(preferences="multiple"), result(preferences=[{"scope": "other", "action": "add"}]),
                      result(preferences=[{"scope": "guide", "action": "invalid"}]),
                      result(preferences=[{"scope": "current", "action": "add"},
                                          {"scope": "normal", "action": "clear"}]),
                      result(records=["write"]), result(web=True), result(document=None),
                      result(tool="web.search"), result(mode="teach"), result() + " prose"):
            with self.subTest(reply=reply):
                intent = self.resolve("Save my Guide mode preference.", reply, reply)
                self.assertTrue(intent.clarification)
                self.assertFalse(intent.writable or intent.read or intent.web)
                self.assertEqual(len(self.calls), 2)

    def test_compatible_endpoint_without_structured_output(self):
        intent = self.resolve("What did we measure?", ("", "The provider returned HTTP 422."),
                              "```json\n" + result(noteLookup="read") + "\n```")
        self.assertTrue(intent.note_lookup)
        self.assertTrue(self.calls[0][1])
        self.assertIsNone(self.calls[1][1])

    def test_real_provider_errors_stay_visible(self):
        for error in ("Provider returned HTTP 429.", "HTTP 429 on structured output",
                      "Context limit reached", "Provider timed out"):
            self.assertIsNone(self.resolve("Help", ("", error)))
            self.assertEqual(self.error, error)
            self.assertEqual(len(self.calls), 1)

    def test_native_reentry_does_not_reinterpret_the_user(self):
        resolver = IntentResolver()
        first = self.resolve("Look up the result.", result(web="search"), resolver=resolver)
        second = self.resolve("Wire-only reminder", resolver=resolver)
        self.assertEqual(self.calls, [])
        self.assertIs(first, second)
