import { request } from "./index";

/** An agent is a person's own specialist: a name, instructions and the role it starts from. The role
 * supplies the model, sampling and tools; the agent adds its own working instructions on top. */
export type Agent = {
  id: string;
  name: string;
  description: string;
  instructions: string;
  role: string;
  model: string;
  max_conversations: number;
  created: number;
  updated: number;
};

const AGENTS = "/v1/agents";
const one = (name: string): string => `${AGENTS}/${encodeURIComponent(name)}`;

export function listAgents(): Promise<Agent[]> {
  return request<Agent[]>(AGENTS);
}

export function createAgent(body: {
  name: string;
  description?: string;
  instructions?: string;
  role?: string;
  model?: string;
  max_conversations?: number;
}): Promise<Agent> {
  return request<Agent>(AGENTS, { method: "POST", body });
}

export function getAgent(name: string): Promise<Agent> {
  return request<Agent>(one(name));
}

export function changeAgent(
  name: string,
  body: {
    description?: string;
    instructions?: string;
    role?: string;
    model?: string;
    max_conversations?: number;
  },
): Promise<Agent> {
  return request<Agent>(one(name), { method: "PATCH", body });
}

export function deleteAgent(name: string): Promise<void> {
  return request<void>(one(name), { method: "DELETE" });
}