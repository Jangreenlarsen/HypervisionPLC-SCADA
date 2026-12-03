<script lang="ts">
  import { post, type Me } from '../lib/api';

  // `embedded`: inde i login-overlayet ved udløbet session (App.svelte) — uden egen ramme og top-margin; brugernavnet er udfyldt
  let { onlogin, embedded = false, username: initialUser = '' }: { onlogin: (me: Me) => void; embedded?: boolean; username?: string } = $props();
  // svelte-ignore state_referenced_locally — kun startværdien (det udløbne brugernavn) bruges; brugeren kan rette den
  let username = $state(initialUser);
  let password = $state('');
  let error = $state('');
  let busy = $state(false);

  async function submit(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    error = '';
    busy = true;
    try {
      onlogin(await post<Me>('/api/auth/login', { username: username.trim(), password }));
    } catch (err) {
      error = (err as Error).message;
      password = '';
    } finally {
      busy = false;
    }
  }
</script>

<form class="login" class:panel={!embedded} class:embedded onsubmit={submit}>
  {#if !embedded}<h2>Log ind</h2>{/if}
  {#if error}<div class="error" role="alert">{error}</div>{/if}
  <label>Brugernavn<input bind:value={username} autocomplete="username" autocapitalize="off" spellcheck="false" required /></label>
  <!-- svelte-ignore a11y_autofocus -->
  <label>Adgangskode<input type="password" bind:value={password} autocomplete="current-password" required autofocus={embedded} /></label>
  <button class="primary" type="submit" disabled={busy || !username || !password}>Log ind</button>
</form>

<style>
  .login {
    max-width: 360px;
    margin: 10vh auto 0;
    display: flex;
    flex-direction: column;
    gap: .75rem;
  }
  .login.embedded { max-width: none; margin: 0; }
  label { display: flex; flex-direction: column; gap: .25rem; font-size: .9rem; color: var(--muted); }
</style>
