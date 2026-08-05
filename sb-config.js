// Built at Berkeley — optional Supabase config for the builders page.
//
// The "Add a builder" form works out of the box using your browser (localStorage).
// To make additions PERSIST and be SHARED across everyone who opens the page,
// connect a free Supabase project:
//   1. Create a project at https://supabase.com
//   2. Run the SQL in SUPABASE.md (creates the `builders` table + policies)
//   3. Paste your Project URL and anon (public) key below, then redeploy.
//
// Leave both blank to keep additions in the browser only (nothing breaks).
// The anon key is meant to be public in the browser — Row Level Security governs it.
window.BW_SUPABASE = {
  url: "",   // e.g. "https://xxxxxxxxxxxx.supabase.co"
  key: ""    // the anon / public key
};
