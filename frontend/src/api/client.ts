// Thin fetch wrapper. Always sends cookies (credentials: 'include') so the
// httpOnly session cookie authenticates requests. No tokens are ever read or
// stored by JavaScript.

export interface ApiError {
  error: string;
  message?: string;
  [key: string]: unknown;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      credentials: "include",
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw Object.assign(new Error("Backend is not reachable. Is Flask running on port 5000?"), {
      status: 0,
      payload: {
        error: "backend_unreachable",
        message: "Backend is not reachable. Is Flask running on port 5000?",
      },
    });
  }

  const text = await res.text();
  let data: unknown = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = {
      error: "non_json_response",
      message: "Backend returned an unexpected response.",
    };
  }

  if (!res.ok) {
    const err = data as ApiError;
    throw Object.assign(new Error(err.message || err.error || `Request failed (${res.status})`), {
      status: res.status,
      payload: err,
    });
  }
  return data as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body),
  patch: <T>(path: string, body?: unknown) => request<T>("PATCH", path, body),
  del: <T>(path: string) => request<T>("DELETE", path),
};
