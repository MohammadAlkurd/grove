"""Opt-in study procedures. Once approved they are ordinary editable skills."""

STUDY_SKILLS = {
    "Read and summarize a PDF": (
        "Use when: summarizing a textbook, chapter, page range or supplied pages.\n"
        "Match every requested topic to a passage before writing. Combine topics when space is tight. "
        "For a sequence of events, use this outline:\n"
        "- Background: date and causes [Page N]\n"
        "- Timeline: exact times and events in order [Page N]\n"
        "- Outcome: consequences with numbers and units [Page N]\n"
        "Adapt the outline to the question. Cite physical page numbers. Flag missing evidence."
    ),
    "Create an exam from source pages": (
        "Use when: writing a quiz, worksheet, exam or answer key from a document.\n"
        "Map each question to an explicit fact in the supplied pages. Check the requested "
        "count, page coverage and difficulty. Follow the learner's layout. "
        "For a separate key, use two numbered lists:\n"
        "Questions: one question per item. End each short question with a question mark. "
        "Leave space for the learner to answer.\n"
        "Answer key: start a new page or the requested second file. "
        "Put all solutions here, in question order. Give a second file a distinct title."
    ),
    "Cross-check sources": (
        "Use when: verifying a claim or comparing sources, including web search results.\n"
        "Identify what each source directly supports. Distinguish independent accounts from copies. "
        "Keep event dates separate from publication dates. Only report a publisher or publication date "
        "if the evidence states it. Cite the supplied source name, page or URL beside each finding. "
        "For a short conclusion, give only the verdict and strongest evidence, then explain "
        "any conflicting evidence or gaps. Omit headings and introductions. Respect the requested length. "
        "Keep private notes and document text out of web queries."
    ),
}
