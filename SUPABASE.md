# Supabase backend (optional) for the builders page

The **Add a builder** form on `builders.html` works with no setup — additions save
to your browser (localStorage). To make them **persist and be shared** across
everyone who opens the page, connect Supabase. It's free and takes ~5 minutes.

I can't create the account for you (that's yours to own), but everything else is
wired up — you just paste two values.

## 1. Create a project
Sign up at <https://supabase.com> and create a new project (free tier is fine).

## 2. Create the table + policies
Open the project's **SQL editor** and run:

```sql
create table if not exists builders (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  cat text,
  affil text,
  built text,
  linkedin text,
  twitter text,
  github text,
  proj text,
  notes text,
  added_by text,                                         -- adder's name/email, for display
  created_by uuid references auth.users default auth.uid(),
  created_at timestamptz default now()
);

alter table builders enable row level security;

-- Anyone can READ; only signed-in users can ADD; you can only DELETE your own.
create policy "public read"      on builders for select using (true);
create policy "authed insert"    on builders for insert to authenticated with check (auth.uid() = created_by);
create policy "delete own"       on builders for delete to authenticated using (auth.uid() = created_by);
```

Already created the table from an earlier version? Just add the column:

```sql
alter table builders add column if not exists added_by text;
```

## Enable email sign-in (magic links)
The page uses passwordless **magic-link** sign-in. In your Supabase project:
**Authentication → Providers → Email** — make sure **Email** is enabled (it is by
default). Under **Authentication → URL Configuration**, add your site's URL (e.g.
your GitHub Pages URL, and `http://localhost:8765` for local testing) to
**Redirect URLs** so the magic link returns to the page.

## 3. Paste your credentials
In **Project Settings → API**, copy the **Project URL** and the **anon public** key,
then put them in `sb-config.js`:

```js
window.BW_SUPABASE = {
  url: "https://YOURPROJECT.supabase.co",
  key: "YOUR-ANON-PUBLIC-KEY"
};
```

Reload `builders.html`. The status line under the form should now read
**"☁ Synced to your Supabase database"**, and added builders show a **☁ community**
badge instead of **✎ added by you**.

## How it behaves
- **Configured** → the page shows a **Sign in to add** prompt. Enter your email,
  click the magic link, and the add form unlocks; additions are shared and show a
  **☁ community** badge. You can delete only the builders you added.
- **Signed out** → you can still browse and search everything; you just can't add.
- **Blank / CDN blocked** → silently falls back to localStorage (no sign-in needed,
  additions are personal to your browser). Nothing breaks.
- **Curated builders** stay baked into the page (from `agent/builders_data.py`);
  Supabase only stores *community* additions.
- The anon key is safe to expose in the browser — Row Level Security (the policies
  above) governs access: public read, authenticated insert, delete-your-own.
