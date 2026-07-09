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
  // FormData (file uploads) is sent as-is: the browser sets the multipart
  // Content-Type (with boundary) itself, so we must NOT set it here.
  const isForm = typeof FormData !== "undefined" && body instanceof FormData;
  try {
    res = await fetch(path, {
      method,
      credentials: "include",
      headers: body && !isForm ? { "Content-Type": "application/json" } : undefined,
      body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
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
  postForm: <T>(path: string, form: FormData) => request<T>("POST", path, form),
  patch: <T>(path: string, body?: unknown) => request<T>("PATCH", path, body),
  del: <T>(path: string) => request<T>("DELETE", path),
};
