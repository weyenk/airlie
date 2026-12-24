import { request } from "./index";

export type LocationRow = {
  id: string;
  name: string;
  type: string;
  status: string;
  reason: string | null;
  repos?: { name: string; branch: string; path?: string }[];
};

export type LocationList = { default: string; locations: LocationRow[] };

export function listLocations(): Promise<LocationList> {
  return request<LocationList>("/v1/airlie/chat/locations");
}

export function listBranches(repo: string): Promise<{ branches: string[]; default: string }> {
  const path = repo.split("/").map(encodeURIComponent).join("/");
  return request(`/v1/airlie/chat/repos/${path}/branches`);
}
