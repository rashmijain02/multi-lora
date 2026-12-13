from __future__ import annotations

import math

from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore

from beginning_workshop import email_to_text, get_embeddings, load_emails


def test_vectors_are_deterministic_and_normalized():
    embeddings = get_embeddings()
    first = embeddings.embed_query("Flight to Austin")
    assert first == get_embeddings().embed_query("Flight to Austin")
    assert math.isclose(sum(v * v for v in first), 1.0)
    empty = embeddings.embed_query("")
    assert math.isclose(sum(v * v for v in empty), 1.0)
    assert len(embeddings.embed_documents(["a b", "c"])) == 2


def test_in_memory_vector_store_finds_relevant_emails():
    store = InMemoryVectorStore(get_embeddings())
    store.add_documents([Document(email_to_text(e), metadata={"id": e.id}) for e in load_emails()])
    expected = {
        "When does my flight to Austin leave?": "e-004",
        "server outage": "e-002",
        "receipt for my expense report": "e-008",
        "team lunch": "e-009",
    }
    for query, email_id in expected.items():
        assert store.similarity_search(query, k=1)[0].metadata["id"] == email_id
