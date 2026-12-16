import { describe, expect, it } from "vitest";
import { callOf, stubJson } from "@/test-utils/fetch-stub";
import { addSquadMember, addSquadTask, changeSquadTask, createSquad, deleteSquad, getSquad, listSquads } from "./squads";

describe("the squads client", () => {
  it("reads the squads", async () => {
    const fetchMock = stubJson([]);
    await listSquads();
    expect(callOf(fetchMock, 0)).toMatchObject({ url: "/v1/squads", method: "GET" });
  });

  it("makes a squad", async () => {
    const fetchMock = stubJson({});
    await createSquad({ name: "ship-it", leader: "architect", description: "first" });
    expect(callOf(fetchMock, 0)).toMatchObject({
      url: "/v1/squads",
      method: "POST",
      body: { name: "ship-it", leader: "architect", description: "first" },
    });
  });

  it("reads, deletes and adds to one squad", async () => {
    const fetchMock = stubJson({});
    await getSquad("ship-it");
    await deleteSquad("ship-it");
    await addSquadMember("ship-it", "reviewer");
    await addSquadTask("ship-it", { subject: "fix the gate" });
    expect(callOf(fetchMock, 0).url).toBe("/v1/squads/ship-it");
    expect(callOf(fetchMock, 1)).toMatchObject({ url: "/v1/squads/ship-it", method: "DELETE" });
    expect(callOf(fetchMock, 2)).toMatchObject({ url: "/v1/squads/ship-it/members", method: "POST", body: { name: "reviewer" } });
    expect(callOf(fetchMock, 3)).toMatchObject({ url: "/v1/squads/ship-it/tasks", method: "POST" });
  });

  it("moves one task", async () => {
    const fetchMock = stubJson({});
    await changeSquadTask("ship-it", "1", { status: "done" });
    expect(callOf(fetchMock, 0)).toMatchObject({
      url: "/v1/squads/ship-it/tasks/1",
      method: "PATCH",
      body: { status: "done" },
    });
  });

  it("escapes a squad name that is not a plain word", async () => {
    const fetchMock = stubJson({});
    await getSquad("ship it/now");
    expect(callOf(fetchMock, 0).url).toBe("/v1/squads/ship%20it%2Fnow");
  });
});