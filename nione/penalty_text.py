"""Normalize explicit ESPN penalty awards before team matching in the live parser."""
import re

# Full sentences only. Reports about a possible award or a kick already taken
# go through the original parser with their original meaning.
AWARD = re.compile(
    r"^(?:penalty (?:awarded to|for)|var decision:\s*penalty(?: awarded to| for)?|"
    r"p[eê]nalti (?:marcado |confirmado )?para|p[ée]nalty (?:accord[ée] )?pour)"
    r"\s+(?P<club>[^.!?:;()\n]+)[.!]?\s*$", re.IGNORECASE)
RESOLVED = re.compile(r"\b(?:review|checking|check|possible|potential|missed|saved|goal|"
                      r"cancelled|canceled|overturned|reversed|scored|shootout|converted|"
                      r"perdido|defendido|anulado|gol|revisão|convertido|annulé|manqué)\b",
                      re.IGNORECASE)


def canonical_award(text):
    if not isinstance(text, str) or RESOLVED.search(text):
        return text
    sentence = text.strip()
    match = AWARD.fullmatch(sentence)
    if not match:
        return text
    club = match.group("club").strip()
    if not sentence.lower().startswith(("penalty ", "var ")):
        club = re.sub(r"^(?:(?:o|a|le|la|les)\s+|l['’])", "", club, flags=re.IGNORECASE)
    return "Penalty " + club + "." if club else text


def adapt(reader):
    def read(text, teams, defending=None):
        return reader(canonical_award(text), teams, defending)
    return read
