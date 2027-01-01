// Login screen, plus one-time creation of the first manager.
const $ = (id) => document.getElementById(id);

function landing(user) {
  const next = new URLSearchParams(location.search).get("next");
  // Only same-site paths, never a full URL. Surveyors are always sent to their own screen.
  if (user.role === "manager" && next && next.startsWith("/") && !next.startsWith("//")) return next;
  return homeFor(user);
}

$("loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const user = await api("/api/auth/login", { json: { username: f.get("username"), password: f.get("password") }, noRedirect: true });
    location.href = landing(user);
  } catch (err) { toast(err.message, true); }
};

$("setupForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  if (f.get("password") !== f.get("password2")) return toast("הסיסמאות לא זהות", true);
  try {
    const user = await api("/api/auth/setup", { json: {
      username: f.get("username"), full_name: f.get("full_name"), password: f.get("password"),
      setup_code: f.get("setup_code"),
    }, noRedirect: true });
    location.href = landing(user);
  } catch (err) { toast(err.message, true); }
};

(async () => {
  try {
    location.href = landing(await api("/api/auth/me", { noRedirect: true }));
    return;
  } catch {}
  const { setup_needed, setup_code_needed } = await api("/api/auth/status");
  $(setup_needed ? "setupCard" : "loginCard").classList.remove("hidden");
  $("setupCode").classList.toggle("hidden", !setup_code_needed);
  $("setupForm").elements.setup_code.required = !!setup_code_needed;
  (setup_needed ? $("setupForm") : $("loginForm")).querySelector("input").focus();
})();
