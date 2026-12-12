""" how the agent hands back its final answer 
citations arrive structured instead of regex
"""

from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, Field

SUBMIT_ANSWER= "submit_answer"

SUBMIT_ANSWER_TOOL= {
    "name": SUBMIT_ANSWER,
    "description":(
        "Submit your final answer. Call this exactly once, when you have gathered enough "
        "evidence, instead of writing the answer as plain text. `answer` is Markdown that "
        "references evidence with inline markers [1], [2], ... which index (1-based) into "
        "`citations`. Each citation is a file path and line range that a tool showed you."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties":{
            "answer": {
                "type": "string",
                "description": "Markdown answer. Lead with the direct answer, then supporting detail, "
                "with [n] markers pointing at citations.",
            },

            "citations":{
                "type": "array",
                "description": "Evidence for the answer, in the order of their [n] markers.",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "File path relative to the repo root."},
                        "start_line": {"type": "integer"},
                        "end_line": {"type": "integer"},
                    },
                    "required": ["path", "start_line", "end_line"],
                    "additionalProperties": False,
                },
            },
            # model rating of how sure its of is own answer
            "confidence": {
                "type": "string",
                "enum": ["high", "medium", "low"],
                "description": "high: verified directly in the code. medium: mostly verified, some "
                "inference. low: partial evidence.",
            },
        },

        "required":["answer","citations","confidence"],
        "additionalProperties":False,
    },
}

class CitationIn(BaseModel):
    path: str
    start_line: int
    end_line:int

class SubmittedAnswer(BaseModel):
    answer: str= Field(min_length=1)
    citations: list[CitationIn]
    confidence:Literal["high", "medium","low"]
