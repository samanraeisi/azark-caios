import { InstructRequestPayload, InstructApiResponse } from "@/types/chat";
import { bffFetch } from "@/lib/bff/clientFetch";

export async function sendChatInstruction(payload: InstructRequestPayload): Promise<InstructApiResponse> {
  return bffFetch<InstructApiResponse>("/api/chat/instruct", {
    method: "POST",
    body: JSON.stringify({
      instruction: payload.instruction,
      target_agent: payload.target_agent || "azark-dev-01",
    }),
  });
}
