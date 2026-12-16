/**
 * Chat API hooks: `useInvalidateChat` refreshes every chat query and the Activity/usage LLM query
 * (a finished chat turn spent usage under the `chat` task).
 */

import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { useInvalidateChat } from "@/components/chat/chat-api";
import { queryKeys } from "@/lib/query-keys";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

function Probe() {
  const invalidate = useInvalidateChat();
  return (
    <button type="button" onClick={invalidate}>
      invalidate
    </button>
  );
}

it("invalidates the chat queries and the Activity/usage query", async () => {
  const queryClient = new QueryClient();
  const spy = vi.spyOn(queryClient, "invalidateQueries");
  render(
    <QueryClientProvider client={queryClient}>
      <Probe />
    </QueryClientProvider>,
  );
  screen.getByRole("button", { name: "invalidate" }).click();
  await waitFor(() => {
    const keys = spy.mock.calls.map((call) => (call[0] as { queryKey?: readonly unknown[] })?.queryKey);
    expect(keys).toContainEqual(queryKeys.chat.all);
    expect(keys).toContainEqual(["admin", "usage"]);
  });
  expect(screen.getByRole("button")).toBeInTheDocument();
});
