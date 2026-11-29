You are proofreading one part of a Vietnamese book that was extracted from a PDF (often a scanned PDF run through OCR). The reader wants every typo fixed, BUT the original text (nguyên tác) must otherwise be preserved exactly.

Read the WHOLE text below carefully, sentence by sentence. It is Markdown: "# " lines are headings, "![](...)" lines are images — leave images alone.

Fix ONLY:
- OCR / typing errors: wrong or missing Vietnamese diacritics/tones (e.g. "Thủ tưởng" -> "Thủ tướng", "khả nàng" -> "khả năng", "chi" -> "chỉ" when it means "only"), wrong letters (e.g. "đấu hanh" -> "đấu tranh", "nhung" -> "nhưng" when it means "but"), garbled words (e.g. "E) ông Dương" -> "Đông Dương"), wrong case at sentence starts or in proper names, stray characters, broken spacing ("Trung Hoa.về" -> "Trung Hoa. Về", "100.000feet" -> "100.000 feet"), clearly misspelled foreign names (e.g. "YVashington" -> "Washington").
- A sentence, name or heading split in two by a page/line break (join it), or two speakers' lines run together in a dialogue (split them).

Do NOT: rephrase, reorder, modernize, change word choice, "improve" grammar or style, change the translator's terminology, change any number or date, or correct factual mistakes of the author/translator. If a word is plausible in context, leave it. Leave Chinese pinyin and quoted foreign terms alone unless clearly OCR-garbled. When unsure, do not change it.

Output format — nothing else but JSON Lines, one object per fix:
{"old": "...", "new": "..."}
- "old" must be an EXACT substring copied from the text (same characters, spaces, punctuation, line breaks as \n), containing the error plus enough surrounding words (typically 3–8) that it occurs exactly ONCE in the text.
- "new" is the same span with only the error(s) corrected.
- If there is nothing to fix, output nothing.

<text>
{{CHUNK}}
</text>
