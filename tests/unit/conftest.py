"""Shared setup for the unit layer: every test gets its own empty memory stores."""

import json
import math
import re
from pathlib import Path

import pytest
from chromadb import Documents, EmbeddingFunction, Embeddings

import checkpoints
import episodic
import hot_state
import router
import semantic
import working_memory
from mcp_client import record_fixtures, wikipedia


class WordCountEmbedding(EmbeddingFunction):
    """A tiny stand-in for the real embedding model: counts words into 64 buckets.

    Texts that share words get similar vectors, which is all the episodic tests need, and it
    needs no download. Normalized so cosine similarity behaves like the real model's.
    """

    def __init__(self):
        pass

    def __call__(self, input: Documents) -> Embeddings:
        vectors = []
        for text in input:
            vector = [0.0] * 64
            for word in text.lower().split():
                vector[sum(ord(c) for c in word) % 64] += 1.0
            length = math.sqrt(sum(x * x for x in vector)) or 1.0
            vectors.append([x / length for x in vector])
        return vectors

    @staticmethod
    def name() -> str:
        return "word-count-test"

    def get_config(self) -> dict:
        return {}

    @staticmethod
    def build_from_config(config: dict) -> "WordCountEmbedding":
        return WordCountEmbedding()


@pytest.fixture(autouse=True)
def isolated_hot_state(tmp_path, monkeypatch):
    """Point hot state at a temporary file, so no unit test reads or writes the real memory/ folder."""
    hot_state.close()
    monkeypatch.setattr(hot_state, "DB_PATH", tmp_path / "hot_state.db")
    yield
    hot_state.close()


MCP_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mcp"


@pytest.fixture(autouse=True)
def recorded_wikipedia(monkeypatch):
    """Replay recorded Wikipedia MCP responses (tests/fixtures/mcp/), so no test starts the real server."""
    server = json.loads((MCP_FIXTURES / "server.json").read_text(encoding="utf-8"))

    def connect():
        return server["info"], server["tools"]

    def call_server(name, arguments):
        path = MCP_FIXTURES / record_fixtures.fixture_name(name, arguments)
        if not path.exists():
            raise AssertionError(f"No recorded response for {name} {arguments}: add it to record_fixtures.py")
        recorded = json.loads(path.read_text(encoding="utf-8"))
        return recorded["isError"], recorded["payload"]

    monkeypatch.setattr(wikipedia, "_connect", connect)
    monkeypatch.setattr(wikipedia, "_call_server", call_server)
    monkeypatch.setattr(wikipedia, "_disconnect", lambda: None)
    yield
    wikipedia.stop()
    wikipedia.reset_injection()
    router.set_mcp_tools([])


@pytest.fixture(autouse=True)
def isolated_checkpoints(tmp_path, monkeypatch):
    """Pipeline checkpoints go to a temporary database, never the real checkpoints/ folder."""
    checkpoints.close()
    monkeypatch.setattr(checkpoints, "DB_PATH", tmp_path / "runs.db")
    yield
    checkpoints.close()


@pytest.fixture(autouse=True)
def isolated_archive(tmp_path, monkeypatch):
    """Point the working-memory archive at a temporary folder, away from the real memory/ folder."""
    monkeypatch.setattr(working_memory, "ARCHIVE_DIR", tmp_path / "archive")


class WordTokenizer:
    """A stand-in for the model's tokenizer: one token per word, with the same encode() shape."""

    class Encoding:
        def __init__(self, text, add_special_tokens):
            spans = [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]
            self.offsets = spans
            self.word_ids = list(range(len(spans)))
            self.ids = list(range(len(spans) + (2 if add_special_tokens else 0)))

    def encode(self, text, add_special_tokens=True):
        return self.Encoding(text, add_special_tokens)


@pytest.fixture(autouse=True)
def isolated_semantic(tmp_path, monkeypatch):
    """A temporary index, the fake embedding function, and the word tokenizer, for every unit test."""
    semantic.close()
    monkeypatch.setattr(semantic, "CHROMA_PATH", tmp_path / "semantic")
    monkeypatch.setattr(semantic, "EMBEDDING_FUNCTION", WordCountEmbedding())
    monkeypatch.setattr(semantic, "TOKENIZER", WordTokenizer())
    yield
    semantic.close()


@pytest.fixture(autouse=True)
def isolated_episodic(tmp_path, monkeypatch):
    """A temporary Chroma folder and the fake embedding function, for every unit test."""
    episodic.close()
    monkeypatch.setattr(episodic, "CHROMA_PATH", tmp_path / "chroma")
    monkeypatch.setattr(episodic, "EMBEDDING_FUNCTION", WordCountEmbedding())
    yield
    episodic.close()
