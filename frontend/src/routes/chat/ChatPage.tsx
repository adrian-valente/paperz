/**
 * Chat page (`/chat`, `/chat/$conversationId`; sprint 7): the list of the user's conversations and
 * a conversation thread. Lane C4 builds it; until then the page says chat is coming.
 */

import { useParams } from "@tanstack/react-router";

export function ChatPage() {
  const params = useParams({ strict: false });
  const conversationId = typeof params.conversationId === "string" ? params.conversationId : null;
  return (
    <div className="mx-auto w-full max-w-3xl py-4">
      <h1 className="font-serif text-2xl text-ink">Chat</h1>
      <p className="mt-2 text-[0.9375rem] text-ink-2">
        {conversationId === null
          ? "Chat with a paper or your whole library is coming soon."
          : "This conversation will open here soon."}
      </p>
    </div>
  );
}
