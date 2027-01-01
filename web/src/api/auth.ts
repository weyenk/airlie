// The sign-in and people routes (`/v1/auth`), and the passkey ceremonies. The server speaks py_webauthn's JSON
// (bytes as base64url). Current Safari and Chrome convert it themselves (parseCreationOptionsFromJSON, toJSON);
// the helpers here cover the rest. Sign-in calls are `quiet401`: a refused passkey is not "you were signed out".

import { request, setKey } from "./index";

export type Role = "admin" | "member";

export type Me = { user_id: string; name: string; role: Role; via: string; update_panel?: boolean };

/** A person. `credentials` (how many passkeys) and `has_password` come with the admin's list only: between
 * them they say whether the person has joined, since a password signup adds no passkey. */
export type User = { id: string; name: string; login: string | null; role: Role; created_at: number; credentials?: number; has_password?: boolean };

/** A link to hand a person (`/join/<token>`), when it lapses (epoch seconds), and who it is for. */
export type Invite = { url: string; expires_at: number; user: User };

/** What the sign-in screen may offer. `oidc` is the server's answer to "does this install have an IdP" — the
 * same condition that decides whether `/v1/auth/oidc/start` exists at all, so a default install reports false
 * and the screen shows exactly what it showed before SSO existed. */
export type SignInOptions = { oidc: boolean };

/** Ask before the screen offers anything: `/v1/auth/oidc/start` answers 302 to the IdP, so a browser that
 * discovered it by probing would be sent off-site. A server that cannot answer is a server with no IdP as far
 * as this screen is concerned, so the caller keeps whatever it showed and tries again with the next load.
 *
 * `key: ""` so no stored admin key rides along: this is sent from the sign-in screen, where a person who has a
 * key in this browser is exactly the person whose answer should not depend on it. `quiet401` because this route
 * answers a stranger for a reason (see its docstring in `auth/api.py`), and it has no business signing anybody
 * out of a page they were already on. */
export function signInOptions(init: { quiet401?: boolean } = {}): Promise<SignInOptions> {
  return request<SignInOptions>("/v1/auth/signin/options", { key: "", quiet401: true, ...init });
}

/** Admin only. */
export function listUsers(init: { quiet401?: boolean } = {}): Promise<User[]> {
  return request<User[]>("/v1/auth/users", init);
}

/** Sign in with the admin key: a call that needs it, answered with the key, then kept. A refused key is an
 * ApiError with status 401 and is not kept. */
export async function signInWithKey(key: string): Promise<void> {
  await request("/v1/models", { key, quiet401: true });
  setKey(key);
}

/** Who an invite is for (the registration options name them), without using it up. A used or expired invite is an
 * ApiError with status 410. */
export async function peekInvite(invite: string): Promise<string> {
  const options = await request<Json>("/v1/auth/register/options", { method: "POST", body: { invite }, quiet401: true, key: "" });
  return String(options.user?.displayName || options.user?.name || "");
}

export function createInvite(body: { name: string; role: Role; login?: string | null }, init: { quiet401?: boolean } = {}): Promise<Invite> {
  return request<Invite>("/v1/auth/invites", { method: "POST", body, ...init });
}

/** A fresh link for an existing person: a lapsed invite, or a passkey on another device. */
export function inviteAgain(userId: string, init: { quiet401?: boolean } = {}): Promise<Invite> {
  return request<Invite>(`/v1/auth/users/${encodeURIComponent(userId)}/invites`, { method: "POST", ...init });
}

export function deleteUser(userId: string, init: { quiet401?: boolean } = {}): Promise<void> {
  return request<void>(`/v1/auth/users/${encodeURIComponent(userId)}`, { method: "DELETE", ...init });
}

// ---- passkeys (WebAuthn) ----

export function bufToB64url(buf: ArrayBuffer): string {
  let s = "";
  for (const b of new Uint8Array(buf)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function b64urlToBuf(text: string): ArrayBuffer {
  const b64 = text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out.buffer;
}

type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any -- WebAuthn's JSON is the server library's

function withBuffers(options: Json, kind: "create" | "get"): Json {
  const o: Json = { ...options, challenge: b64urlToBuf(options.challenge) };
  if (kind === "create") o.user = { ...options.user, id: b64urlToBuf(options.user.id) };
  for (const k of ["excludeCredentials", "allowCredentials"]) {
    if (options[k]) o[k] = options[k].map((c: Json) => ({ ...c, id: b64urlToBuf(c.id) }));
  }
  return o;
}

function creationOptions(json: Json): PublicKeyCredentialCreationOptions {
  const P = (globalThis as Json).PublicKeyCredential;
  return (P?.parseCreationOptionsFromJSON ? P.parseCreationOptionsFromJSON(json) : withBuffers(json, "create")) as PublicKeyCredentialCreationOptions;
}

export function requestOptions(json: Json): PublicKeyCredentialRequestOptions {
  const P = (globalThis as Json).PublicKeyCredential;
  return (P?.parseRequestOptionsFromJSON ? P.parseRequestOptionsFromJSON(json) : withBuffers(json, "get")) as PublicKeyCredentialRequestOptions;
}

/** A credential as JSON the server verifies (what `toJSON()` gives where it exists). */
export function credentialToJSON(cred: PublicKeyCredential): Json {
  if (typeof (cred as Json).toJSON === "function") return (cred as Json).toJSON();
  const r = cred.response as Json;
  const response: Json = { clientDataJSON: bufToB64url(r.clientDataJSON) };
  if (r.attestationObject) {
    response.attestationObject = bufToB64url(r.attestationObject);
    response.transports = typeof r.getTransports === "function" ? r.getTransports() : [];
  } else {
    response.authenticatorData = bufToB64url(r.authenticatorData);
    response.signature = bufToB64url(r.signature);
    response.userHandle = r.userHandle ? bufToB64url(r.userHandle) : null;
  }
  return {
    id: cred.id,
    rawId: bufToB64url(cred.rawId),
    type: cred.type,
    authenticatorAttachment: cred.authenticatorAttachment ?? null,
    clientExtensionResults: cred.getClientExtensionResults?.() ?? {},
    response,
  };
}

export function passkeysSupported(): boolean {
  return Boolean((globalThis as Json).PublicKeyCredential && navigator.credentials?.create);
}

/** Register a passkey from an invite token and sign in; resolves with the person. A used or expired invite is an
 * ApiError with status 410. */
export async function passkeyRegister(invite: string): Promise<User> {
  const options = await request<Json>("/v1/auth/register/options", { method: "POST", body: { invite }, quiet401: true, key: "" });
  const cred = (await navigator.credentials.create({ publicKey: creationOptions(options) })) as PublicKeyCredential;
  const out = await request<{ user: User }>("/v1/auth/register/verify", {
    method: "POST",
    body: { invite, credential: credentialToJSON(cred) },
    quiet401: true,
    key: "",
  });
  setKey("");
  return out.user;
}

/** Whether nobody has joined yet, so the first admin can be created with an email and a password. */
export function setupOpen(): Promise<{ open: boolean }> {
  return request<{ open: boolean }>("/v1/auth/setup", { key: "", quiet401: true });
}

/** Create the first admin with an email and a password and sign in as them. */
export async function setupAdmin(body: { name: string; email: string; password: string }): Promise<User> {
  const out = await request<{ user: User }>("/v1/auth/setup", { method: "POST", body, quiet401: true, key: "" });
  setKey("");
  return out.user;
}

/** Sign in with an email and a password; resolves with the person. */
export async function passwordLogin(email: string, password: string): Promise<User> {
  const out = await request<{ user: User }>("/v1/auth/login/password", {
    method: "POST",
    body: { email, password },
    quiet401: true,
    key: "",
  });
  setKey("");
  return out.user;
}

/** An invited person sets an email and a password and is signed in. */
export async function registerPassword(invite: string, email: string, password: string): Promise<User> {
  const out = await request<{ user: User }>("/v1/auth/register/password", {
    method: "POST",
    body: { invite, email, password },
    quiet401: true,
    key: "",
  });
  setKey("");
  return out.user;
}

export type MyPassword = { email: string | null; has_password: boolean };

export function myPassword(): Promise<MyPassword> {
  return request<MyPassword>("/v1/auth/password");
}

export function setMyPassword(body: { email: string; password: string; current_password?: string }): Promise<MyPassword> {
  return request<MyPassword>("/v1/auth/password", { method: "PUT", body });
}

/** Add a passkey for the person already signed in. */
export async function enrollPasskey(): Promise<User> {
  const options = await request<Json>("/v1/auth/passkeys/options", { method: "POST" });
  const cred = (await navigator.credentials.create({ publicKey: creationOptions(options) })) as PublicKeyCredential;
  const out = await request<{ user: User }>("/v1/auth/passkeys/verify", {
    method: "POST",
    body: { credential: credentialToJSON(cred) },
  });
  return out.user;
}

/** Create the first admin with a new passkey on this device and sign in as them. */
export async function setupPasskey(name: string): Promise<User> {
  const options = await request<Json>("/v1/auth/setup/passkey/options", {
    method: "POST",
    body: { name },
    quiet401: true,
    key: "",
  });
  const cred = (await navigator.credentials.create({ publicKey: creationOptions(options) })) as PublicKeyCredential;
  const out = await request<{ user: User }>("/v1/auth/setup/passkey/verify", {
    method: "POST",
    body: { name, credential: credentialToJSON(cred) },
    quiet401: true,
    key: "",
  });
  setKey("");
  return out.user;
}

/** Sign in with a passkey already on this device (or synced to it); resolves with the person. */
export async function passkeyLogin(): Promise<User> {
  const options = await request<Json>("/v1/auth/login/options", { method: "POST", quiet401: true, key: "" });
  const cred = (await navigator.credentials.get({ publicKey: requestOptions(options) })) as PublicKeyCredential;
  const out = await request<{ user: User }>("/v1/auth/login/verify", {
    method: "POST",
    body: { credential: credentialToJSON(cred) },
    quiet401: true,
    key: "",
  });
  // Drop any leftover admin key so later /v1 calls use the session cookie, not a stale Bearer.
  setKey("");
  return out.user;
}
