from __future__ import annotations

from typing import Literal

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from pydantic import BaseModel, Field

from beginning_workshop import (
    FakeEmailChatModel,
    email_to_text,
    get_chat_model,
    get_email_by_id,
    get_email_tools,
)


class Triage(BaseModel):
    category: Literal["operations", "finance", "travel", "other"]
    urgency: Literal["low", "medium", "high"]
    needs_reply: bool
    summary: str = Field(description="One sentence.")


def email_text(email_id: str) -> str:
    email = get_email_by_id(email_id)
    assert email is not None
    return email_to_text(email)


def test_get_chat_model_is_fake_in_tests():
    assert isinstance(get_chat_model(), FakeEmailChatModel)


def test_invoke_is_deterministic_and_on_theme():
    model = FakeEmailChatModel()
    assert model.invoke("Hello!").content.startswith("Hello! I'm your email assistant")
    summary = model.invoke("Summarize this email:\n\n" + email_text("e-002")).content
    assert summary.startswith("Summary: URGENT: checkout server outage")
    assert summary == model.invoke("Summarize this email:\n\n" + email_text("e-002")).content
    draft = model.invoke("Draft a reply to this email:\n\n" + email_text("e-001")).content
    assert draft.startswith("Hi Maya,") and draft.rstrip().endswith("Alex")


def test_pasted_email_text_does_not_change_the_instruction():
    # e-004 says "Please reply within 24 hours" but the instruction is to classify.
    model = FakeEmailChatModel()
    assert model.invoke("Classify this email:\n\n" + email_text("e-004")).content == "travel"


def test_chain_with_system_prompt_classifies_every_category():
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", "Triage emails into operations / finance / travel / other."),
            ("human", "{email}"),
        ]
    )
    chain = prompt | FakeEmailChatModel() | StrOutputParser()
    labels = {i: chain.invoke({"email": email_text(i)}) for i in ("e-001", "e-002", "e-004")}
    assert labels == {"e-001": "finance", "e-002": "operations", "e-004": "travel"}
    assert chain.invoke({"email": email_text("e-009")}) == "other"


def test_chat_history_memory():
    model = FakeEmailChatModel()
    history = [
        SystemMessage("You are a helpful email assistant."),
        HumanMessage("Hi, my name is Priya."),
        AIMessage("Nice to meet you!"),
        HumanMessage("What is my name?"),
    ]
    assert "Priya" in model.invoke(history).content
    assert "don't know" in model.invoke("What is my name?").content


def test_retrieved_context_is_used():
    answer = FakeEmailChatModel().invoke(
        "Answer from the context.\nContext:\nYour flight departs 07:10.\n\nQuestion: When?"
    )
    assert answer.content == "Based on the retrieved emails: Your flight departs 07:10."


def test_stream_and_batch():
    model = FakeEmailChatModel()
    chunks = list(model.stream("Hello there"))
    assert len(chunks) > 3
    assert "".join(c.content for c in chunks) == model.invoke("Hello there").content
    assert [m.content for m in model.batch(["Hi", "Hi"])] == [model.invoke("Hi").content] * 2


def test_bind_tools_returns_tool_calls_then_final_text():
    model = FakeEmailChatModel().bind_tools(get_email_tools())
    first = model.invoke([HumanMessage("Find emails about the invoice")])
    assert first.content == ""
    assert first.tool_calls[0]["name"] == "search_inbox"
    assert first.tool_calls[0]["args"] == {"query": "invoice"}
    tool_message = ToolMessage("e-001 | Invoice", tool_call_id=first.tool_calls[0]["id"])
    final = model.invoke([HumanMessage("Find emails about the invoice"), first, tool_message])
    assert final.tool_calls == []
    assert final.content == "Here is what I found:\ne-001 | Invoice"


def test_tool_argument_extraction():
    model = FakeEmailChatModel().bind_tools(get_email_tools())
    calls = model.invoke("Who is Omar, and what is on my calendar on Thursday?").tool_calls
    assert {c["name"]: c["args"] for c in calls} == {
        "lookup_contact": {"name": "Omar"},
        "check_calendar": {"day": "thursday"},
    }
    calls = model.invoke("Please open email e-007 and find related ones").tool_calls
    assert [(c["name"], c["args"]) for c in calls] == [("get_email", {"email_id": "e-007"})]
    assert model.invoke("Hello").tool_calls == []


def test_custom_tools_match_by_name():
    from langchain_core.tools import tool

    @tool
    def translate_text(text: str) -> str:
        """Translate text to French."""
        return "bonjour"

    call = FakeEmailChatModel().bind_tools([translate_text]).invoke("Translate hello").tool_calls
    assert call[0]["name"] == "translate_text"


def test_streaming_tool_calls():
    model = FakeEmailChatModel().bind_tools(get_email_tools())
    chunks = list(model.stream("Check my calendar for Friday"))
    merged = chunks[0]
    for chunk in chunks[1:]:
        merged += chunk
    assert merged.tool_calls[0]["name"] == "check_calendar"
    assert merged.tool_calls[0]["args"] == {"day": "friday"}


def test_structured_output_triage():
    structured = FakeEmailChatModel().with_structured_output(Triage, method="function_calling")
    result = structured.invoke("Triage this email:\n\n" + email_text("e-002"))
    assert result == Triage(
        category="operations",
        urgency="high",
        needs_reply=True,
        summary=result.summary,
    )
    assert result.summary.startswith("URGENT: checkout server outage")
    quiet = structured.invoke(email_text("e-012"))
    assert (quiet.category, quiet.needs_reply) == ("operations", False)


def test_structured_output_arbitrary_models_and_include_raw():
    class Item(BaseModel):
        title: str
        done: bool = False

    class Anything(BaseModel):
        score: float = Field(ge=0, le=0.5)
        count: int = Field(ge=3)
        tags: list[str]
        items: list[Item]
        nested: Triage | None = None
        reply_subject: str
        draft_body: str

    model = FakeEmailChatModel()
    result = model.with_structured_output(Anything, method="function_calling").invoke(
        email_text("e-004")
    )
    assert result.score == 0.5 and result.count == 3
    assert result.nested is not None and result.nested.category == "travel"
    assert result.reply_subject == "Re: Flight booking confirmed: Seattle to Austin"
    assert result.draft_body.startswith("Hi Travel,")
    raw = model.with_structured_output(Triage, include_raw=True).invoke("hi")
    assert isinstance(raw["parsed"], Triage) and raw["parsing_error"] is None
    as_dict = model.with_structured_output(Triage.model_json_schema()).invoke("hotel booking")
    assert as_dict["category"] == "travel"


def test_create_agent_loop_terminates():
    agent = create_agent(FakeEmailChatModel(), get_email_tools(), system_prompt="Be helpful.")
    result = agent.invoke({"messages": [HumanMessage("Who is Lena?")]})
    kinds = [type(m).__name__ for m in result["messages"]]
    assert kinds == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
    assert "Lena Fischer" in result["messages"][-1].content


def test_hand_built_graph_with_tool_node_and_memory():
    tools = get_email_tools()
    model = FakeEmailChatModel().bind_tools(tools)

    def agent(state: MessagesState) -> dict:
        return {"messages": [model.invoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("agent", agent)
    builder.add_node("tools", ToolNode(tools))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", tools_condition)
    builder.add_edge("tools", "agent")
    graph = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "test"}}
    answer = graph.invoke({"messages": [("user", "Open email e-003")]}, config)
    assert "service restored" in answer["messages"][-1].content
    graph.invoke({"messages": [("user", "My name is Sam")]}, config)
    answer = graph.invoke({"messages": [("user", "What is my name?")]}, config)
    assert "Sam" in answer["messages"][-1].content
    assert "flowchart" in graph.get_graph().draw_mermaid() or "graph TD" in (
        graph.get_graph().draw_mermaid()
    )
