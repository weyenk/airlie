import { request } from "./index";

/** A squad is a leader and the agents it hands work to. `tasks` is its list: each one is claimed, worked and
 * then done, and may block another. */
export type SquadTaskStatus = "pending" | "in_progress" | "done";

export type SquadTask = {
  id: string;
  subject: string;
  description: string;
  active_form: string;
  status: SquadTaskStatus;
  owner: string | null;
  blocked_by: string[];
};

export type Squad = {
  name: string;
  leader: string;
  description: string;
  created: number;
  updated: number;
  members: string[];
  tasks: SquadTask[];
};

const SQUADS = "/v1/squads";
const one = (name: string): string => `${SQUADS}/${encodeURIComponent(name)}`;

export function listSquads(): Promise<Squad[]> {
  return request<Squad[]>(SQUADS);
}

export function createSquad(body: { name: string; leader: string; description?: string }): Promise<Squad> {
  return request<Squad>(SQUADS, { method: "POST", body });
}

export function getSquad(name: string): Promise<Squad> {
  return request<Squad>(one(name));
}

export function deleteSquad(name: string): Promise<void> {
  return request<void>(one(name), { method: "DELETE" });
}

export function addSquadMember(name: string, member: string): Promise<Squad> {
  return request<Squad>(`${one(name)}/members`, { method: "POST", body: { name: member } });
}

export function addSquadTask(name: string, body: { subject: string; description?: string; active_form?: string }): Promise<SquadTask> {
  return request<SquadTask>(`${one(name)}/tasks`, { method: "POST", body });
}

export function changeSquadTask(
  name: string,
  id: string,
  body: { status?: SquadTaskStatus; assignee?: string; subject?: string; blocked_by?: string[] },
): Promise<SquadTask> {
  return request<SquadTask>(`${one(name)}/tasks/${encodeURIComponent(id)}`, { method: "PATCH", body });
}

/** What a squad run reported: each member's work, in the order they did it. */
export type SquadRun = { ok: boolean; text: string };

export function runSquad(name: string, brief: string): Promise<SquadRun> {
  return request<SquadRun>(`${one(name)}/run`, { method: "POST", body: { brief } });
}