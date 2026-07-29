/**
 * Settings: an Apple-style grouped list over `/api/settings`, plus the panels
 * that are more than a switch — agent access, the system report, and whatever
 * setup was left for later.
 *
 * Every write sends only the keys that changed, and the header says honestly
 * whether the last one landed.
 */
import {
  ArrowClockwise,
  CheckCircle,
  SignOut,
  WarningCircle,
} from "@phosphor-icons/react";
import { useCallback, useEffect, useState } from "react";
import {
  Badge,
  Button,
  Empty,
  Select,
  Skeleton,
  Spinner,
  Switch,
  TextField,
} from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import { apiGet, apiPost, errorMessage } from "../auth/api";
import { useAuth } from "../auth/useAuth";
import {
  skippedSteps,
  type StepId,
  type StepMeta,
} from "../onboarding/progress";
import { McpConnect } from "./McpConnect";
import {
  BROWSER_STORAGE_NOTE,
  preferencesFrom,
  savePreferences,
  type HomePreferences,
  type PrefStorage,
} from "./preferences";
import { SettingsNav, type SettingsNavItem } from "./SettingsNav";
import { SettingsRow, SettingsSection } from "./SettingsList";
import { Slider } from "./Slider";
import { SystemPanel } from "./SystemPanel";
import { TimeRange } from "./TimeRange";
import { TokensPanel } from "./TokensPanel";
import type { CapabilitiesResponse, RuntimeConfig } from "./types";
import { useSettings } from "./useSettings";
import "./settings.css";

export interface SettingsProps {
  /** Reopen setup at a given step. Wired by the app shell when it has a route. */
  onResumeSetup?: (step: StepId) => void;
  /** Section to scroll to, from `#/settings/<section>`. */
  section?: string | null;
}

/** The rail beside the page. Order matches the sections below. */
const SECTIONS: readonly SettingsNavItem[] = [
  { id: "general", label: "General" },
  { id: "security", label: "Passcode & security" },
  { id: "notifications", label: "Notifications" },
  { id: "recording", label: "Recording" },
  { id: "recognition", label: "Recognition" },
  { id: "audio", label: "Audio" },
  { id: "sensing", label: "WiFi sensing" },
  { id: "agent", label: "Agent access" },
  { id: "system", label: "System" },
  { id: "setup", label: "Setup checklist" },
];

const AUDIO_MODELS = [
  { value: "tiny.en", label: "tiny.en — fastest, least accurate" },
  { value: "base.en", label: "base.en — the balanced default" },
  { value: "small.en", label: "small.en — slower, more accurate" },
  { value: "medium.en", label: "medium.en — slowest, most accurate" },
];

const NOTIFY_FLOORS = [
  { value: "info", label: "Everything" },
  { value: "low", label: "Low and above" },
  { value: "medium", label: "Medium and above" },
  { value: "high", label: "High and above" },
  { value: "critical", label: "Critical only" },
];

export function Settings({ onResumeSetup, section }: SettingsProps) {
  const { runtime, loading, error, save, patch, flush, reload } = useSettings();
  const { status } = useAuth();
  const passcodeMissing = status !== null && !status.configured;
  const [caps, setCaps] = useState<CapabilitiesResponse | null>(null);
  const onCapabilities = useCallback((next: CapabilitiesResponse) => {
    setCaps(next);
  }, []);

  if (loading && !runtime) {
    return (
      <div className="set-page">
        <Skeleton height={180} radius="var(--r-lg)" />
        <Skeleton height={240} radius="var(--r-lg)" />
      </div>
    );
  }

  if (!runtime) {
    return (
      <div className="set-page">
        <Empty
          icon={<WarningCircle size={22} />}
          title="Settings could not load"
          description={error ?? "AEGIS did not answer."}
          action={<Button onClick={reload}>Try again</Button>}
        />
      </div>
    );
  }

  // The rail flags anything that needs attention, so an unprotected install
  // is visible from anywhere on the page rather than only where you scrolled.
  const navItems = SECTIONS.map((item) =>
    item.id === "security" && passcodeMissing ? { ...item, attention: true } : item,
  );

  const audioCap = caps?.intel?.audio;
  const audioBlocked = audioCap ? !audioCap.available : false;

  return (
    <div className="set-layout">
      <div className="set-page">
        <div className="set-savebar">
          <SaveState state={save} />
        </div>

      <GeneralSection
        runtime={runtime}
        autoMode={runtime.auto_mode_enabled}
        onAutoMode={(v) => patch({ auto_mode_enabled: v })}
      />

      <SettingsSection
        id="notifications"
      title="Notifications"
        description="When AEGIS is allowed to interrupt you, and for what."
      >
        <SettingsRow
          label="Quiet hours"
          description="Only critical alerts get through during this window."
          stack
        >
          <TimeRange
            start={runtime.quiet_hours_start}
            end={runtime.quiet_hours_end}
            startLabel="Quiet from"
            endLabel="Quiet until"
            onChange={({ start, end }) =>
              patch({ quiet_hours_start: start, quiet_hours_end: end })
            }
          />
        </SettingsRow>

        <SettingsRow
          label="Notifications at all"
          description="The master switch. Off means AEGIS records but never interrupts."
          control={
            <Switch
              checked={runtime.alerts_enabled}
              onChange={(v) => patch({ alerts_enabled: v })}
              ariaLabel="Notifications at all"
            />
          }
        />
        <SettingsRow
          label="macOS banner"
          description="Show a native notification on this Mac."
          control={
            <Switch
              checked={runtime.notify_macos_banner}
              onChange={(v) => patch({ notify_macos_banner: v })}
              ariaLabel="macOS banner"
            />
          }
        />
        <SettingsRow
          label="Incidents"
          control={
            <Switch
              checked={runtime.notify_incident}
              onChange={(v) => patch({ notify_incident: v })}
              ariaLabel="Notify about incidents"
            />
          }
        />
        <SettingsRow
          label="Someone at the perimeter"
          control={
            <Switch
              checked={runtime.notify_perimeter}
              onChange={(v) => patch({ notify_perimeter: v })}
              ariaLabel="Notify about the perimeter"
            />
          }
        />
        <SettingsRow
          label="Loitering"
          control={
            <Switch
              checked={runtime.notify_loitering}
              onChange={(v) => patch({ notify_loitering: v })}
              ariaLabel="Notify about loitering"
            />
          }
        />
        <SettingsRow
          label="Watchlist sightings"
          control={
            <Switch
              checked={runtime.notify_watchlist}
              onChange={(v) => patch({ notify_watchlist: v })}
              ariaLabel="Notify about watchlist sightings"
            />
          }
        />
        <SettingsRow
          label="Falls"
          control={
            <Switch
              checked={runtime.notify_fall}
              onChange={(v) => patch({ notify_fall: v })}
              ariaLabel="Notify about falls"
            />
          }
        />
        <SettingsRow
          label="Unusual occupancy"
          description="Someone in a room that is normally empty at this hour."
          control={
            <Switch
              checked={runtime.notify_occupancy_anomaly}
              onChange={(v) => patch({ notify_occupancy_anomaly: v })}
              ariaLabel="Notify about unusual occupancy"
            />
          }
        />
        <SettingsRow
          label="Messages from your agent"
          control={
            <Switch
              checked={runtime.notify_agent_notify}
              onChange={(v) => patch({ notify_agent_notify: v })}
              ariaLabel="Notify when the agent sends a message"
            />
          }
        />
        <SettingsRow
          label="Agent severity floor"
          description="The lowest severity your agent is told about."
          control={
            <Select
              label="Agent severity floor"
              className="set-hide-label"
              options={NOTIFY_FLOORS}
              value={runtime.agent_notify_floor}
              onChange={(e) => patch({ agent_notify_floor: e.target.value })}
            />
          }
        />
        <WebhookRow
          value={runtime.incident_webhook_url}
          onChange={(v) => patch({ incident_webhook_url: v })}
          onBlur={flush}
        />
      </SettingsSection>

      <SettingsSection
        id="recording"
      title="Recording"
        description="What gets written to disk, and for how long."
      >
        <SettingsRow
          label="Record on motion"
          description="Save a clip whenever a camera sees movement."
          control={
            <Switch
              checked={runtime.motion_record}
              onChange={(v) => patch({ motion_record: v })}
              ariaLabel="Record on motion"
            />
          }
        />
        <SettingsRow label="Clip length" stack>
          <Slider
            label="Clip length"
            description="How long a motion clip runs after movement stops."
            value={runtime.motion_record_seconds}
            min={2}
            max={30}
            step={1}
            format={(v) => `${v} s`}
            scaleLabels={["2 s", "30 s"]}
            onChange={(v) => patch({ motion_record_seconds: v })}
          />
        </SettingsRow>
        <SettingsRow label="Keep captures for" stack>
          <Slider
            label="Keep captures for"
            description="Photos older than this are deleted. Zero keeps them forever."
            value={runtime.capture_retention_days}
            min={0}
            max={180}
            step={1}
            format={(v) => (v === 0 ? "forever" : `${v} days`)}
            scaleLabels={["forever", "180 days"]}
            onChange={(v) => patch({ capture_retention_days: v })}
          />
        </SettingsRow>
        <SettingsRow label="Empty the bin after" stack>
          <Slider
            label="Empty the bin after"
            description="Deleted clips are purged this long after you remove them."
            value={runtime.bin_retention_days}
            min={0}
            max={90}
            step={1}
            format={(v) => (v === 0 ? "immediately" : `${v} days`)}
            scaleLabels={["immediately", "90 days"]}
            onChange={(v) => patch({ bin_retention_days: v })}
          />
        </SettingsRow>
        <SettingsRow
          label="Storage saver"
          description="Skip daily captures for people AEGIS already recognises."
          control={
            <Switch
              checked={runtime.skip_known_captures}
              onChange={(v) => patch({ skip_known_captures: v })}
              ariaLabel="Storage saver"
            />
          }
        />
        <SettingsRow
          label="Bin clips of known people"
          description="Move a clip to the bin when everyone in it was recognised."
          control={
            <Switch
              checked={runtime.auto_delete_known_clips}
              onChange={(v) => patch({ auto_delete_known_clips: v })}
              ariaLabel="Bin clips of known people"
            />
          }
        />
      </SettingsSection>

      <SettingsSection
        id="recognition"
      title="Recognition"
        description="How readily AEGIS decides two faces are the same person."
      >
        <SettingsRow label="Face match threshold" stack>
          <Slider
            label="Face match threshold"
            description="Higher is stricter: fewer wrong matches, more strangers. 0.48 is the tested default."
            value={runtime.face_match_threshold}
            min={0.3}
            max={0.75}
            step={0.01}
            format={(v) => v.toFixed(2)}
            scaleLabels={["0.30 — loose", "0.75 — strict"]}
            onChange={(v) => patch({ face_match_threshold: v })}
          />
        </SettingsRow>
        <SettingsRow label="Unknown debounce" stack>
          <Slider
            label="Unknown debounce"
            description="How many unmatched frames in a row before a new stranger is created."
            value={runtime.unknown_debounce}
            min={1}
            max={20}
            step={1}
            format={(v) => `${v} frames`}
            scaleLabels={["1", "20"]}
            onChange={(v) => patch({ unknown_debounce: v })}
          />
        </SettingsRow>
      </SettingsSection>

      <SettingsSection
        id="audio"
      title="Audio intelligence"
        description="Local transcription. Audio never leaves this machine."
        action={
          audioCap ? (
            <Badge tone={audioCap.available ? "ok" : "warn"} dot>
              {audioCap.available ? "Available" : "Not installed"}
            </Badge>
          ) : null
        }
      >
        <SettingsRow
          label="Listen and transcribe"
          description="Capture from the microphone, detect speech, and write transcripts."
          disabledReason={
            audioBlocked
              ? audioCap?.reason ?? "faster-whisper is not installed."
              : undefined
          }
          control={
            <Switch
              checked={runtime.audio_enabled}
              disabled={audioBlocked}
              onChange={(v) => patch({ audio_enabled: v })}
              ariaLabel="Listen and transcribe"
            />
          }
        >
          {audioBlocked && audioCap?.hint ? (
            <code className="set-hint t-caption">{audioCap.hint}</code>
          ) : null}
        </SettingsRow>
        <SettingsRow
          label="Model"
          description="Bigger models are more accurate and slower."
          control={
            <Select
              label="Transcription model"
              className="set-hide-label"
              options={AUDIO_MODELS}
              value={runtime.audio_model}
              disabled={audioBlocked}
              onChange={(e) => patch({ audio_model: e.target.value })}
            />
          }
        />
        <SettingsRow label="Keep transcripts for" stack>
          <Slider
            label="Keep transcripts for"
            value={runtime.audio_retention_days}
            min={1}
            max={90}
            step={1}
            format={(v) => `${v} days`}
            scaleLabels={["1 day", "90 days"]}
            disabled={audioBlocked}
            onChange={(v) => patch({ audio_retention_days: v })}
          />
        </SettingsRow>
        <SettingsRow
          label="Learn names from speech"
          description={'Suggest a name when someone says "my name is…" on camera.'}
          control={
            <Switch
              checked={runtime.audio_name_learning}
              disabled={audioBlocked}
              onChange={(v) => patch({ audio_name_learning: v })}
              ariaLabel="Learn names from speech"
            />
          }
        />
      </SettingsSection>

      <SettingsSection
        id="sensing"
      title="WiFi sensing"
        description="Presence and breathing through walls, from CSI on ESP32 boards."
      >
        <SettingsRow
          label="WiFi sensing"
          control={
            <Switch
              checked={runtime.sensors_enabled}
              onChange={(v) => patch({ sensors_enabled: v })}
              ariaLabel="WiFi sensing"
            />
          }
        />
        <SettingsRow
          label="Test mode"
          description="Runs three simulated nodes so the UI has something to show. Everything it produces is simulated data, not readings from your house."
          control={
            <Switch
              checked={runtime.sensor_test_mode}
              onChange={(v) => patch({ sensor_test_mode: v })}
              ariaLabel="Test mode with simulated data"
            />
          }
        />
        <SettingsRow
          label="Radio tomography"
          description="Locate people from how their body disturbs the links between boards. Needs at least two placed boards."
          control={
            <Switch
              checked={runtime.wifi_rti_enabled}
              onChange={(v) => patch({ wifi_rti_enabled: v })}
              ariaLabel="Radio tomography"
            />
          }
        />
      </SettingsSection>

      <SettingsSection
        id="agent"
      title="Agent access"
        description="The tokens an agent uses, and how to point one at this install."
      >
        <TokensPanel />
        <div className="set-divider" />
        <McpConnect variant="settings" />
      </SettingsSection>

      <SecuritySection
        requireLocal={runtime.require_auth_local}
        onRequireLocal={(v) => patch({ require_auth_local: v })}
      />

      <SettingsSection
        id="system"
      title="System"
        description="What is installed and working on this machine."
      >
        <SystemPanel onCapabilities={onCapabilities} />
      </SettingsSection>

        <SetupChecklist onResume={onResumeSetup} />
      </div>

      <SettingsNav items={navItems} initial={section} />
    </div>
  );
}

/* ── General ──────────────────────────────────────────────────────── */

interface ModeSnapshot {
  mode: string;
  available: { mode: string; label: string; description: string }[];
}

function GeneralSection({
  runtime,
  autoMode,
  onAutoMode,
}: {
  runtime: RuntimeConfig;
  autoMode: boolean;
  onAutoMode: (value: boolean) => void;
}) {
  const read = preferencesFrom(runtime);
  const [prefs, setPrefs] = useState<HomePreferences>(read.prefs);
  const [storage, setStorage] = useState<PrefStorage>(read.storage);
  const [draftName, setDraftName] = useState<string | null>(null);
  const [savingName, setSavingName] = useState(false);
  const [mode, setMode] = useState<ModeSnapshot | null>(null);
  const [modeError, setModeError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const snapshot = await apiGet<ModeSnapshot>("/api/mode", controller.signal);
        if (!cancelled) setMode(snapshot);
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setModeError(errorMessage(err));
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  async function saveName() {
    if (draftName === null) return;
    setSavingName(true);
    try {
      const res = await savePreferences({ name: draftName.trim() });
      setPrefs(res.prefs);
      setStorage(res.storage);
      setDraftName(null);
    } finally {
      setSavingName(false);
    }
  }

  async function changeMode(next: string) {
    const previous = mode;
    setMode((m) => (m ? { ...m, mode: next } : m));
    try {
      const snapshot = await apiPost<ModeSnapshot>("/api/mode", { mode: next });
      setMode(snapshot);
      setModeError(null);
    } catch (err) {
      setMode(previous);
      setModeError(errorMessage(err));
    }
  }

  const nameValue = draftName ?? prefs.name;

  return (
    <SettingsSection title="General" id="general">
      <SettingsRow
        label="Your name"
        description="Used in notifications and when your agent reports back."
        stack
      >
        <div className="set-inline-form">
          <TextField
            label="Your name"
            className="set-hide-label"
            value={nameValue}
            placeholder="Alec"
            autoComplete="name"
            onChange={(e) => setDraftName(e.target.value)}
          />
          <Button
            variant="primary"
            disabled={draftName === null || draftName.trim() === prefs.name}
            loading={savingName}
            onClick={() => void saveName()}
          >
            Save
          </Button>
        </div>
        {storage === "browser" ? (
          <p className="t-caption set-muted">{BROWSER_STORAGE_NOTE}</p>
        ) : null}
      </SettingsRow>

      <SettingsRow
        label="Security mode"
        description={
          mode?.available.find((a) => a.mode === mode.mode)?.description ??
          "How strictly AEGIS reacts to what it sees."
        }
        control={
          mode ? (
            <Select
              label="Security mode"
              className="set-hide-label"
              value={mode.mode}
              options={mode.available.map((a) => ({
                value: a.mode,
                label: a.label,
              }))}
              onChange={(e) => void changeMode(e.target.value)}
            />
          ) : (
            <Spinner size={15} label="Loading security modes" />
          )
        }
      />
      {modeError ? (
        <p className="t-caption set-warn" role="alert">
          {modeError}
        </p>
      ) : null}

      <SettingsRow
        label="Follow the learned schedule"
        description="Let AEGIS switch modes on its own once it has watched your routine for two weeks."
        control={
          <Switch
            checked={autoMode}
            onChange={onAutoMode}
            ariaLabel="Follow the learned schedule"
          />
        }
      />

      <SettingsRow
        label="Appearance"
        description="AEGIS has one light theme, on every page. There is no dark mode."
      />
    </SettingsSection>
  );
}

/* ── Security ─────────────────────────────────────────────────────── */

function SecuritySection({
  requireLocal,
  onRequireLocal,
}: {
  requireLocal: boolean;
  onRequireLocal: (value: boolean) => void;
}) {
  const { logout, status, refresh } = useAuth();
  // No passcode yet — this is a first-time set, not a change, so there is no
  // "current" to ask for and demanding one would be an unescapable loop.
  const isFirstSet = status !== null && !status.configured;
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function change() {
    if (next.length < 4) {
      setError("Use at least four characters.");
      return;
    }
    if (next !== confirm) {
      setError("The two new passcodes do not match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await apiPost<{ ok: boolean }>("/api/auth/passcode", {
        current: isFirstSet ? "" : current,
        new: next,
      });
      setCurrent("");
      setNext("");
      setConfirm("");
      setDone(true);
      // The server keeps this session alive and hands back a fresh cookie, so
      // there is no need to bounce the user to the lock screen. Re-read the
      // status so the warning banner disappears immediately.
      await refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function signOut() {
    try {
      await logout();
    } finally {
      useAegisStore.getState().setAuthRequired(true);
    }
  }

  return (
    <SettingsSection title="Security" id="security">
      <SettingsRow label="Change passcode" stack>
        <div className="set-passcode">
          {isFirstSet ? null : (
            <TextField
              label="Current passcode"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
            />
          )}
          <TextField
            label={isFirstSet ? "Passcode" : "New passcode"}
            type="password"
            autoComplete="new-password"
            value={next}
            onChange={(e) => setNext(e.target.value)}
          />
          <TextField
            label={isFirstSet ? "Repeat the passcode" : "Repeat the new passcode"}
            type="password"
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            error={error ?? undefined}
          />
        </div>
        <div className="set-inline-actions">
          <Button
            variant="primary"
            loading={busy}
            disabled={(!isFirstSet && !current) || !next}
            onClick={() => void change()}
          >
            {isFirstSet ? "Set passcode" : "Change passcode"}
          </Button>
          {done ? (
            <span className="t-caption set-ok" role="status">
              {isFirstSet
                ? "Passcode set. This console now asks for it."
                : "Changed. Other sessions were signed out."}
            </span>
          ) : null}
        </div>
      </SettingsRow>

      <SettingsRow
        label="Ask for the passcode on this machine too"
        description="Off means anything running on this Mac can reach the API without signing in."
        control={
          <Switch
            checked={requireLocal}
            onChange={onRequireLocal}
            ariaLabel="Ask for the passcode on this machine too"
          />
        }
      />

      <SettingsRow
        label="Sign out"
        description="Ends this browser session. AEGIS keeps watching."
        control={
          <Button icon={<SignOut size={16} />} onClick={() => void signOut()}>
            Sign out
          </Button>
        }
      />
    </SettingsSection>
  );
}

/* ── Setup checklist ──────────────────────────────────────────────── */

function SetupChecklist({ onResume }: { onResume?: (step: StepId) => void }) {
  // Read once on mount: the checklist is written by setup, which is not on
  // screen at the same time as this page.
  const [items] = useState<StepMeta[]>(() => skippedSteps());

  if (items.length === 0) return null;

  return (
    <SettingsSection
      id="setup"
      title="Setup checklist"
      description="What you left for later during setup."
    >
      {items.map((step) => (
        <SettingsRow
          key={step.id}
          label={step.label}
          description={step.outstanding}
          control={
            onResume ? (
              <Button size="sm" onClick={() => onResume(step.id)}>
                Finish this
              </Button>
            ) : undefined
          }
        />
      ))}
    </SettingsSection>
  );
}

/* ── Bits ─────────────────────────────────────────────────────────── */

function WebhookRow({
  value,
  onChange,
  onBlur,
}: {
  value: string;
  onChange: (value: string) => void;
  onBlur: () => void;
}) {
  const invalid = value.trim() !== "" && !/^https?:\/\/\S+$/i.test(value.trim());
  return (
    <SettingsRow label="Incident webhook" stack>
      <TextField
        label="URL to POST every incident to"
        description="Leave empty to disable. An always-on agent can be pushed to rather than polling."
        value={value}
        placeholder="https://example.local/aegis"
        inputMode="url"
        spellCheck={false}
        error={invalid ? "That does not look like an http:// or https:// URL." : undefined}
        onChange={(e) => onChange(e.target.value)}
        onBlur={onBlur}
      />
    </SettingsRow>
  );
}

function SaveState({ state }: { state: ReturnType<typeof useSettings>["save"] }) {
  if (state.kind === "idle") {
    return (
      <span className="t-caption set-muted" role="status">
        Changes save as you make them.
      </span>
    );
  }
  if (state.kind === "saving") {
    return (
      <span className="t-caption set-muted set-savebar__item" role="status">
        <Spinner size={13} /> Saving
      </span>
    );
  }
  if (state.kind === "saved") {
    return (
      <span className="t-caption set-ok set-savebar__item" role="status">
        <CheckCircle size={14} aria-hidden="true" /> Saved
      </span>
    );
  }
  return (
    <span className="t-caption set-warn set-savebar__item" role="alert">
      <ArrowClockwise size={14} aria-hidden="true" /> Not saved: {state.message}
    </span>
  );
}

export default Settings;
