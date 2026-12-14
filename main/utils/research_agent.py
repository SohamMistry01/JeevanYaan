import os
from typing import TypedDict, List, Iterator, Dict, Any
from langchain_groq import ChatGroq
from langchain_community.tools import TavilySearchResults
from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, START, END
from newspaper import Article
from dotenv import load_dotenv
from .logger import log_response_metadata

load_dotenv()

RESEARCH_MODEL = "openai/gpt-oss-120b"

def consistency(response):
    if not response:
        return 0.0
    return len(set(response)) / len(response)


def _build_metadata_for_logging(msg, model_name: str) -> dict:
    """Normalize streaming AIMessageChunk metadata for log_response_metadata."""
    metadata = dict(getattr(msg, "response_metadata", None) or {})
    if "model_name" not in metadata:
        metadata["model_name"] = model_name

    if "token_usage" not in metadata:
        usage_metadata = getattr(msg, "usage_metadata", None)
        if usage_metadata:
            input_tokens = usage_metadata.get("input_tokens", 0)
            output_tokens = usage_metadata.get("output_tokens", 0)
            total_tokens = usage_metadata.get("total_tokens", input_tokens + output_tokens)
            metadata["token_usage"] = {
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": total_tokens,
            }

    return metadata

# --- State Definition ---
class ResearchState(TypedDict):
    topic: str
    urls: List[str]
    articles: List[dict]
    summary: str

# --- Graph Nodes ---

def search_node(state: ResearchState):
    """Searches for relevant articles using Tavily."""
    try:
        # Initialize tool inside the node or globally if preferred
        search_tool = TavilySearchResults(max_results=4)
        results = search_tool.invoke(state['topic'])
        # Handle case where results might be None or malformed
        urls = [res['url'] for res in results] if results else []
        return {"urls": urls}
    except Exception as e:
        print(f"Search error: {e}")
        return {"urls": []}

def scrape_node(state: ResearchState):
    """Scrapes content from the found URLs."""
    scraped_articles = []
    for url in state['urls']:
        try:
            article = Article(url)
            article.download()
            article.parse()
            # Truncate content to avoid context limit issues
            scraped_articles.append({"url": url, "content": article.text[:4000]}) 
        except Exception as e:
            print(f"Could not scrape {url}: {e}")
            # Continue even if one fails
            continue
    return {"articles": scraped_articles}

def summarize_node(state: ResearchState, config: RunnableConfig = None):
    """Generates a summary from the scraped articles."""
    groq_api_key = os.getenv("GROQ_API_KEY")
    if not groq_api_key:
        return {"summary": "Error: GROQ_API_KEY not set."}

    stream_summary = bool((config or {}).get("configurable", {}).get("stream_summary", False))

    try:
        llm = ChatGroq(model=RESEARCH_MODEL, temperature=0, api_key=groq_api_key)
        
        # Create a unified text from all articles
        text_content = ""
        for article in state['articles']:
            text_content += f"--- Article from {article['url']} ---\n\n{article['content']}\n\n"

        if not text_content:
            return {"summary": "No articles could be scraped to generate a summary."}

        prompt = f"""
        You are an expert research assistant.
        Your task is to create a concise, easy-to-read summary in bullet points based on the provided articles for the topic: "{state['topic']}".

        Instructions:
        1.  Synthesize information from all the articles into a single, cohesive summary.
        2.  Do NOT list summaries for each article separately.
        3.  The summary must be in bullet points.
        4.  The tone should be informative and objective.

        Here is the content from the articles:
        {text_content}
        """

        if stream_summary:
            full_msg = None
            for chunk in llm.stream(prompt):
                full_msg = chunk if full_msg is None else full_msg + chunk
            if full_msg is None:
                raise ValueError("No response received from model.")
            summary_result = full_msg
        else:
            summary_result = llm.invoke(prompt)

        # ✅ Log Metadata
        metadata = _build_metadata_for_logging(summary_result, RESEARCH_MODEL)
        log_response_metadata(metadata, "Research Agent")
        summary_text = summary_result.content if isinstance(summary_result.content, str) else str(summary_result.content)
        print("[RESEARCH AGENT Consistency Value] : ", consistency(summary_text))
        return {"summary": summary_text}
    except Exception as e:
        return {"summary": f"Error generating summary: {e}"}

# --- Main Graph Builder & Execution ---

def _build_research_graph():
    builder = StateGraph(ResearchState)
    builder.add_node("search", search_node)
    builder.add_node("scrape", scrape_node)
    builder.add_node("summarize", summarize_node)

    builder.add_edge(START, "search")
    builder.add_edge("search", "scrape")
    builder.add_edge("scrape", "summarize")
    builder.add_edge("summarize", END)

    return builder.compile()


def get_research_summary(topic):
    """
    Main entry point to run the research agent graph.
    """
    if not topic:
        return None

    graph = _build_research_graph()

    try:
        # Invoke Graph
        result = graph.invoke({"topic": topic})
        return {
            "summary": result.get("summary", "No summary generated."),
            "urls": result.get("urls", [])
        }
    except Exception as e:
        return {
            "summary": f"An error occurred during the research process: {str(e)}",
            "urls": []
        }


def stream_research_summary(topic: str) -> Iterator[Dict[str, Any]]:
    """
    Streaming entry point that emits structured events:
      - {"type": "status", "message": "..."} during search/scrape progress
      - {"type": "sources", "urls": [...]} once search returns URLs
      - {"type": "chunk", "content": "..."} during summary generation
      - {"type": "done"} when summary completes successfully
      - {"type": "error", "message": "..."} on failure
    """
    topic = (topic or "").strip()
    if not topic:
        yield {"type": "error", "message": "Please enter a research topic."}
        return

    graph = _build_research_graph()
    streamed_any_chunk = False
    terminal_error = None

    yield {"type": "status", "message": "Searching the web for relevant articles..."}

    try:
        events = graph.stream(
            {"topic": topic},
            config={"configurable": {"stream_summary": True}},
            stream_mode=["messages", "updates"]
        )

        for mode, payload in events:
            if mode == "updates":
                if "search" in payload:
                    urls = payload["search"].get("urls", []) or []
                    yield {"type": "sources", "urls": urls}
                    if urls:
                        yield {
                            "type": "status",
                            "message": f"Found {len(urls)} source{'s' if len(urls) != 1 else ''}. Scraping articles..."
                        }
                    else:
                        yield {"type": "status", "message": "No sources found."}
                elif "scrape" in payload:
                    articles = payload["scrape"].get("articles", []) or []
                    if articles:
                        yield {
                            "type": "status",
                            "message": f"Read {len(articles)} article{'s' if len(articles) != 1 else ''}. Generating summary..."
                        }
                    else:
                        yield {"type": "status", "message": "No articles could be scraped."}
                elif "summarize" in payload:
                    summary = payload["summarize"].get("summary", "")
                    if isinstance(summary, str) and (
                        summary == "Error: GROQ_API_KEY not set."
                        or summary == "No articles could be scraped to generate a summary."
                        or summary.startswith("Error generating summary:")
                    ):
                        terminal_error = summary
            elif mode == "messages":
                message_chunk, metadata = payload
                if metadata.get("langgraph_node") != "summarize":
                    continue
                content = getattr(message_chunk, "content", "")
                if isinstance(content, str) and content:
                    streamed_any_chunk = True
                    yield {"type": "chunk", "content": content}

        if terminal_error:
            yield {"type": "error", "message": terminal_error}
            return

        if not streamed_any_chunk:
            yield {"type": "error", "message": "No summary was generated by the model."}
            return

        yield {"type": "done"}
    except Exception as e:
        yield {"type": "error", "message": f"An error occurred during the research process: {str(e)}"}