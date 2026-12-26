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
        "question count, page coverage and difficulty. Number the answers to match. "
        "Follow the learner's layout. For a separate key, put all questions first without answers. "
        "In a single PDF, start the key on a new page. "
        "For a second file, match the exported questions and give the key a distinct title."
    ),
    "Cross-check sources": (
        "Use when: verifying a claim or comparing sources, including web search results.\n"
        "Check who published each source, its date and what it directly supports. "
        "Distinguish independent accounts from copies. Cite the supplied page or URL beside "
        "each finding. State where sources disagree or evidence is missing. "
        "Keep private notes and document text out of web queries."
    ),
}
