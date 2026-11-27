// Sign-up and sign-in with Amazon Cognito, straight from this page.
//
// The page talks to the Cognito user pool's public API over HTTPS:
//   SignUp -> ConfirmSignUp (6-digit code from email) -> InitiateAuth (email + password)
// Cognito answers with tokens. The ID token (a JWT) goes with every API call,
// and API Gateway's JWT authorizer checks it before any Lambda runs.
// Passwords go only to Cognito; DocQueue's own code never stores them.
window.DocAuth = (() => {
  "use strict";

  const cfg = (window.DOCQUEUE_CONFIG && window.DOCQUEUE_CONFIG.auth) || null;
  const enabled = Boolean(cfg && cfg.clientId && (cfg.region || cfg.endpoint));
  const endpoint = enabled ? (cfg.endpoint || `https://cognito-idp.${cfg.region}.amazonaws.com/`) : "";
  const SESSION_KEY = "docqueue.session";

  // ------------------------------------------------------------ session storage
  let memorySession = null;
  const local = (() => { try { return window.localStorage; } catch { return null; } })();
  function getSession() {
    if (local) {
      try { return JSON.parse(local.getItem(SESSION_KEY) || "null") || memorySession; } catch { /* fall through */ }
    }
    return memorySession;
  }
  function setSession(s) {
    memorySession = s;
    if (!local) return;
    try {
      if (s) local.setItem(SESSION_KEY, JSON.stringify(s)); else local.removeItem(SESSION_KEY);
    } catch { /* storage unavailable: the session lasts until the page closes */ }
  }

  function decode(jwt) {
    try {
      const part = jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
      const bin = atob(part + "=".repeat((4 - (part.length % 4)) % 4));
      return JSON.parse(new TextDecoder().decode(Uint8Array.from(bin, (c) => c.charCodeAt(0))));
    } catch {
      return {};
    }
  }

  // ------------------------------------------------------------ Cognito API
  const FRIENDLY = {
    UsernameExistsException: "An account with this email already exists. Sign in instead.",
    UserNotConfirmedException: "Please verify your email first.",
    NotAuthorizedException: "Incorrect email or password.",
    UserNotFoundException: "Incorrect email or password.",
    CodeMismatchException: "That code is not right. Check the email and try again.",
    ExpiredCodeException: "That code has expired. Ask for a new one.",
    InvalidPasswordException: "Password must be at least 8 characters, with a lowercase letter and a number.",
    LimitExceededException: "Too many attempts. Wait a few minutes and try again.",
    TooManyRequestsException: "Too many attempts. Wait a few minutes and try again.",
    TooManyFailedAttemptsException: "Too many attempts. Wait a few minutes and try again.",
    CodeDeliveryFailureException: "We couldn't send the email. Check the address and try again.",
  };

  async function call(action, body, withClient = true) {
    let res;
    try {
      res = await fetch(endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/x-amz-json-1.1",
          "X-Amz-Target": `AWSCognitoIdentityProviderService.${action}`,
        },
        body: JSON.stringify(withClient ? { ClientId: cfg.clientId, ...body } : body),
      });
    } catch {
      throw Object.assign(new Error("Can't reach the sign-in service. Check your internet connection."), { code: "Network" });
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const code = String(data.__type || "").split("#").pop();
      let message = FRIENDLY[code] || data.message || `Sign-in failed (${res.status})`;
      if (code === "InvalidParameterException" && /password/i.test(data.message || "")) message = FRIENDLY.InvalidPasswordException;
      if (code === "NotAuthorizedException" && /disabled/i.test(data.message || "")) message = "This account has been disabled.";
      throw Object.assign(new Error(message), { code });
    }
    return data;
  }

  function save(result, previous) {
    const s = {
      idToken: result.IdToken,
      accessToken: result.AccessToken,
      refreshToken: result.RefreshToken || (previous && previous.refreshToken),
      expiresAt: Date.now() + (result.ExpiresIn || 3600) * 1000,
    };
    setSession(s);
    return s;
  }

  const clean = (email) => String(email || "").trim().toLowerCase();

  async function signUp(name, email, password) {
    const out = await call("SignUp", {
      Username: clean(email),
      Password: password,
      UserAttributes: [{ Name: "email", Value: clean(email) }, { Name: "name", Value: name.trim() }],
    });
    return { confirmed: Boolean(out.UserConfirmed) };
  }

  function confirm(email, code) {
    return call("ConfirmSignUp", { Username: clean(email), ConfirmationCode: String(code).trim() });
  }

  function resend(email) {
    return call("ResendConfirmationCode", { Username: clean(email) });
  }

  async function signIn(email, password) {
    const out = await call("InitiateAuth", {
      AuthFlow: "USER_PASSWORD_AUTH",
      AuthParameters: { USERNAME: clean(email), PASSWORD: password },
    });
    if (!out.AuthenticationResult) throw new Error("Sign-in needs an extra step that DocQueue doesn't support.");
    save(out.AuthenticationResult);
  }

  function forgot(email) {
    return call("ForgotPassword", { Username: clean(email) });
  }

  function resetPassword(email, code, password) {
    return call("ConfirmForgotPassword", {
      Username: clean(email), ConfirmationCode: String(code).trim(), Password: password,
    });
  }

  let refreshing = null;
  async function getToken() {
    if (!enabled) return null;
    const s = getSession();
    if (!s || !s.idToken) return null;
    if (s.expiresAt - 60000 > Date.now()) return s.idToken;
    if (!s.refreshToken) { setSession(null); return null; }
    refreshing = refreshing || call("InitiateAuth", {
      AuthFlow: "REFRESH_TOKEN_AUTH", AuthParameters: { REFRESH_TOKEN: s.refreshToken },
    })
      .then((out) => save(out.AuthenticationResult, s).idToken)
      .catch(() => { setSession(null); return null; })
      .finally(() => { refreshing = null; });
    return refreshing;
  }

  function user() {
    const s = getSession();
    const c = s ? decode(s.idToken) : {};
    return { sub: c.sub || "", email: c.email || "", name: c.name || "" };
  }

  function forget() { setSession(null); }

  async function signOut() {
    const s = getSession();
    setSession(null);
    if (s && s.accessToken) {
      // Ends the session everywhere; the page is signed out locally either way.
      try { await call("GlobalSignOut", { AccessToken: s.accessToken }, false); } catch { /* already signed out */ }
    }
  }

  return {
    enabled,
    ready: Promise.resolve(),
    signUp, confirm, resend, signIn, forgot, resetPassword, getToken, user, signOut, forget,
  };
})();
