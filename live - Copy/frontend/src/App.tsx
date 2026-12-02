import { FormEvent, useEffect, useRef, useState } from "react";

type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
};

type Conversation = {
  id: number;
  title: string;
  created_at: string;
  updated_at: string;
};

type StoredMessage = {
  id: number;
  role: "user" | "assistant";
  content: string;
  created_at: string;
};

function App() {
  const [message, setMessage] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<number | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [isInitializing, setIsInitializing] = useState(true);
  const [error, setError] = useState("");
  const bottomOfConversation = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomOfConversation.current?.scrollIntoView({ behavior: "auto" });
  }, [messages]);

  useEffect(() => {
    let cancelled = false;

    async function initializeChat() {
      try {
        const response = await fetch("/api/conversations");
        if (!response.ok) throw new Error("Could not load saved conversations.");
        let savedConversations: Conversation[] = await response.json();

        if (savedConversations.length === 0) {
          const createdResponse = await fetch("/api/conversations", { method: "POST" });
          if (!createdResponse.ok) throw new Error("Could not create a conversation.");
          savedConversations = [await createdResponse.json()];
        }

        const activeConversation = savedConversations[0];
        const messageResponse = await fetch(
          `/api/conversations/${activeConversation.id}/messages`,
        );
        if (!messageResponse.ok) throw new Error("Could not load saved messages.");
        const savedMessages: StoredMessage[] = await messageResponse.json();

        if (!cancelled) {
          setConversations(savedConversations);
          setActiveConversationId(activeConversation.id);
          setMessages(
            savedMessages.map((item) => ({
              id: `saved-${item.id}`,
              role: item.role,
              content: item.content,
            })),
          );
        }
      } catch (loadError) {
        if (!cancelled) {
          setError(
            loadError instanceof Error
              ? loadError.message
              : "Could not load saved conversations.",
          );
        }
      } finally {
        if (!cancelled) setIsInitializing(false);
      }
    }

    void initializeChat();
    return () => {
      cancelled = true;
    };
  }, []);

  async function createConversation() {
    if (isStreaming) return;
    setError("");
    try {
      const response = await fetch("/api/conversations", { method: "POST" });
      if (!response.ok) throw new Error("Could not create a new conversation.");
      const conversation: Conversation = await response.json();
      setConversations((current) => [conversation, ...current]);
      setActiveConversationId(conversation.id);
      setMessages([]);
      setMessage("");
    } catch (createError) {
      setError(
        createError instanceof Error
          ? createError.message
          : "Could not create a new conversation.",
      );
    }
  }

  async function selectConversation(conversationId: number) {
    if (isStreaming || conversationId === activeConversationId) return;
    setActiveConversationId(conversationId);
    setMessages([]);
    setError("");
    try {
      const response = await fetch(
        `/api/conversations/${conversationId}/messages`,
      );
      if (!response.ok) throw new Error("Could not load that conversation.");
      const savedMessages: StoredMessage[] = await response.json();
      setMessages(
        savedMessages.map((item) => ({
          id: `saved-${item.id}`,
          role: item.role,
          content: item.content,
        })),
      );
    } catch (loadError) {
      setError(
        loadError instanceof Error
          ? loadError.message
          : "Could not load that conversation.",
      );
    }
  }

  async function sendMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = message.trim();
    if (!text || isStreaming || activeConversationId === null) return;

    const userId = `pending-user-${crypto.randomUUID()}`;
    const assistantId = `pending-assistant-${crypto.randomUUID()}`;
    setMessages((current) => [
      ...current,
      { id: userId, role: "user", content: text },
      { id: assistantId, role: "assistant", content: "" },
    ]);
    setConversations((current) =>
      current.map((conversation) =>
        conversation.id === activeConversationId &&
        conversation.title === "New chat"
          ? { ...conversation, title: text.slice(0, 60) }
          : conversation,
      ),
    );
    setMessage("");
    setError("");
    setIsStreaming(true);

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          conversation_id: activeConversationId,
        }),
      });

      if (!response.ok) {
        const responseText = await response.text();
        let detail = `The chatbot request failed (${response.status}).`;
        try {
          const body: unknown = JSON.parse(responseText);
          if (
            typeof body === "object" &&
            body !== null &&
            "detail" in body &&
            typeof body.detail === "string"
          ) {
            detail = body.detail;
          }
        } catch (parseError) {
          if (!(parseError instanceof SyntaxError)) throw parseError;
        }
        throw new Error(detail);
      }

      if (!response.body) {
        throw new Error("The browser could not read the streamed response.");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunk = decoder.decode(value, { stream: true });
        if (chunk) {
          setMessages((current) =>
            current.map((item) =>
              item.id === assistantId
                ? { ...item, content: item.content + chunk }
                : item,
            ),
          );
        }
      }

      const finalChunk = decoder.decode();
      if (finalChunk) {
        setMessages((current) =>
          current.map((item) =>
            item.id === assistantId
              ? { ...item, content: item.content + finalChunk }
              : item,
          ),
        );
      }
      const conversationsResponse = await fetch("/api/conversations");
      if (conversationsResponse.ok) {
        setConversations(await conversationsResponse.json());
      }
    } catch (requestError) {
      setMessages((current) =>
        current.filter((item) => item.id !== assistantId && item.id !== userId),
      );
      setError(
        requestError instanceof Error
          ? requestError.message
          : "The chatbot request failed unexpectedly.",
      );
    } finally {
      setIsStreaming(false);
    }
  }

  return (
    <main className="chat-app">
      <aside className="chat-sidebar" aria-label="Saved conversations">
        <div className="sidebar-heading">
          <h2>Chats</h2>
          <button
            type="button"
            className="new-chat-button"
            onClick={createConversation}
            disabled={isStreaming || isInitializing}
          >
            <span aria-hidden="true">+</span> New chat
          </button>
        </div>
        <nav className="conversation-list">
          {conversations.map((conversation) => (
            <button
              type="button"
              className={`conversation-item${conversation.id === activeConversationId ? " active" : ""}`}
              key={conversation.id}
              onClick={() => void selectConversation(conversation.id)}
              disabled={isStreaming}
              title={conversation.title}
            >
              {conversation.title}
            </button>
          ))}
        </nav>
      </aside>

      <section className="chat-panel">
        <header className="chat-header">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">C</div>
            <div>
              <h1>Chat</h1>
              <p>Your AI assistant</p>
            </div>
          </div>
          <div className="connection-status" aria-live="polite">
            <span
              className={`status-dot${isStreaming ? " is-streaming" : ""}${error ? " has-error" : ""}`}
            />
            {isStreaming
              ? "Writing response…"
              : error
                ? "Needs attention"
                : "Ready to chat"}
          </div>
        </header>

        <section
          className="conversation"
          aria-label="Conversation"
          aria-live="polite"
          aria-busy={isStreaming || isInitializing}
        >
          {messages.length === 0 ? (
            <div className="welcome">
              <div className="welcome-mark" aria-hidden="true">✦</div>
              <h2>{isInitializing ? "Loading your chats…" : "What can I help with?"}</h2>
              {!isInitializing && <p>Send a message to start a conversation.</p>}
            </div>
          ) : (
            <div className="message-list">
              {messages.map((item) => (
                <article className={`message-row ${item.role}`} key={item.id}>
                  {item.role === "assistant" && (
                    <div className="assistant-avatar" aria-hidden="true">✦</div>
                  )}
                  <div className="message-content">
                    {item.content || (isStreaming && item.role === "assistant" ? (
                      <span className="typing-indicator" aria-label="Assistant is typing">
                        <i />
                        <i />
                        <i />
                      </span>
                    ) : null)}
                    {isStreaming &&
                      item.role === "assistant" &&
                      item.content.length > 0 && (
                        <span className="stream-cursor" aria-hidden="true" />
                      )}
                  </div>
                </article>
              ))}
              <div ref={bottomOfConversation} />
            </div>
          )}
        </section>

        <div className="composer-area">
          {error && <p className="error-message" role="alert">{error}</p>}
          <form className="composer" onSubmit={sendMessage}>
            <input
              value={message}
              onChange={(event) => setMessage(event.target.value)}
              placeholder={isStreaming ? "Assistant is responding…" : "Message your assistant"}
              aria-label="Message"
              disabled={isStreaming || isInitializing || activeConversationId === null}
            />
            <button
              type="submit"
              disabled={!message.trim() || isStreaming || activeConversationId === null}
              aria-label="Send message"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M5 12h14M12 5l7 7-7 7" />
              </svg>
            </button>
          </form>
          <p className="composer-note">Chats are saved on this device</p>
        </div>
      </section>
    </main>
  );
}

export default App;
