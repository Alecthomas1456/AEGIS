/**
 * API tokens: what exists, minting a new one, and revoking one.
 *
 * A freshly minted token is shown exactly once, because the backend only ever
 * stores its fingerprint. The UI says so before it is created, not after.
 */
import { Key, Trash } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useCallback, useEffect, useState } from "react";
import { springFast } from "../../design/motion";
import { Button, Empty, Skeleton, TextField } from "../../design/primitives";
import { apiDelete, apiGet, apiPost, errorMessage } from "../auth/api";
import { CopyBlock } from "./CopyBlock";
import type { ApiTokenInfo } from "./types";

export function TokensPanel() {
  const reduced = useReducedMotion();
  const [tokens, setTokens] = useState<ApiTokenInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [name, setName] = useState("");
  const [minting, setMinting] = useState(false);
  const [mintError, setMintError] = useState<string | null>(null);
  const [fresh, setFresh] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const res = await apiGet<{ tokens: ApiTokenInfo[] }>(
          "/api/auth/tokens",
          controller.signal,
        );
        if (!cancelled) {
          setTokens(res.tokens);
          setError(null);
        }
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setError(errorMessage(err));
        setTokens([]);
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadKey]);

  const reload = useCallback(() => setReloadKey((n) => n + 1), []);

  async function mint() {
    setMinting(true);
    setMintError(null);
    try {
      const res = await apiPost<{ token: string }>("/api/auth/tokens", {
        name: name.trim() || "agent",
      });
      setFresh(res.token);
      setName("");
      reload();
    } catch (err) {
      setMintError(errorMessage(err));
    } finally {
      setMinting(false);
    }
  }

  async function revoke(id: string) {
    setRevoking(id);
    try {
      await apiDelete<{ ok: boolean }>(`/api/auth/tokens/${id}`);
      reload();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setRevoking(null);
    }
  }

  return (
    <div className="set-stack">
      {tokens === null ? (
        <Skeleton height={72} radius="var(--r-md)" />
      ) : tokens.length === 0 ? (
        <Empty
          icon={<Key size={22} />}
          title="No API tokens"
          description="An agent needs a token to reach AEGIS. Create one below."
        />
      ) : (
        <ul className="set-tokens">
          {tokens.map((t) => (
            <li key={t.id} className="set-token">
              <Key size={16} aria-hidden="true" className="set-token__icon" />
              <span className="set-token__text">
                <span className="t-label">{t.name || "unnamed"}</span>
                <span className="t-caption set-muted tabular">
                  {t.preview} · {describeUse(t)}
                </span>
              </span>
              <Button
                size="sm"
                variant="ghost"
                icon={<Trash size={15} />}
                loading={revoking === t.id}
                onClick={() => void revoke(t.id)}
                aria-label={`Revoke the token named ${t.name || "unnamed"}`}
              >
                Revoke
              </Button>
            </li>
          ))}
        </ul>
      )}

      {error ? (
        <div className="set-inline-error" role="alert">
          <p className="t-caption">{error}</p>
          <Button size="sm" onClick={reload}>
            Try again
          </Button>
        </div>
      ) : null}

      {fresh ? (
        <motion.div
          className="set-fresh-token"
          initial={reduced ? false : { opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          transition={reduced ? { duration: 0 } : springFast}
        >
          <CopyBlock
            label="Your new token"
            description="This will not be shown again. Copy it now."
            value={fresh}
            inline
          />
          <Button size="sm" variant="ghost" onClick={() => setFresh(null)}>
            I have copied it
          </Button>
        </motion.div>
      ) : null}

      <div className="set-mint">
        <TextField
          label="New token name"
          description="Name it after the agent that will use it, so you know what you are revoking later."
          value={name}
          placeholder="hermes"
          onChange={(e) => setName(e.target.value)}
          error={mintError ?? undefined}
        />
        <Button variant="primary" loading={minting} onClick={() => void mint()}>
          Create token
        </Button>
      </div>
    </div>
  );
}

function describeUse(token: ApiTokenInfo): string {
  if (!token.last_used) return "never used";
  const when = new Date(token.last_used * 1000);
  return `last used ${when.toLocaleString()}`;
}

export default TokensPanel;
