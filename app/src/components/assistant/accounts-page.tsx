"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { AssistantError } from "@/lib/assistant/api";
import {
  changePreferences,
  disconnect,
  finishSignIn,
  refreshConnections,
  startSignIn,
  takeReturned,
  useConnections,
  usePreferences,
  type Connection,
} from "@/lib/assistant/connections";
import { leaveFor } from "@/lib/assistant/leave";
import { whyNot } from "@/lib/assistant/queries";
import { useAppQueryClient } from "@/lib/query/query-client";
import { cn } from "@/lib/utils";
import { Activity } from "./activity";
import { Instructions } from "./instructions";
import { Notice } from "./notice";

const reason = (error: unknown, otherwise: string) => (error instanceof AssistantError && error.said) || otherwise;

/** The apps the Assistant may use as this person, and when it asks before it changes something. */
export function AccountsPage({ active }: { active: boolean }) {
  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[1020px] flex-col gap-8 px-4 py-8 text-sm leading-[21px] md:px-8 md:py-[52px]">
        <header>
          <h1 className="mb-2 text-[28px] font-medium leading-[34px] tracking-[-0.02em]">Your accounts</h1>
          <p className="max-w-[62ch] text-[15px] leading-[23px]">
            Sign in once. The Assistant can then do what you can do in that app, and nothing more.
          </p>
        </header>
        <div className="flex flex-wrap gap-x-14 gap-y-8">
          <div className="min-w-0 flex-[1.3_1_420px]">
            <Apps active={active} />
            <AskFirst active={active} />
            <ForYou active={active} />
          </div>
          <Activity active={active} />
        </div>
      </div>
    </div>
  );
}

function Apps({ active }: { active: boolean }) {
  const client = useAppQueryClient();
  const apps = useConnections(active);
  const [busy, setBusy] = useState<string | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    const returned = active ? takeReturned() : null;
    if (!returned) return;
    void (async () => {
      setSaid("Finishing the sign-in");
      try {
        const { name } = await finishSignIn(returned);
        setSaid(`${name} is connected.`);
      } catch (error) {
        setSaid(null);
        setProblem(reason(error, "The sign-in could not be finished. Start it again."));
      }
      await refreshConnections(client);
    })();
  }, [active, client]);

  const attempt = async (app: Connection, work: () => Promise<void>, otherwise: string) => {
    if (busy) return;
    setBusy(app.connector);
    setProblem(null);
    setSaid(null);
    try {
      await work();
    } catch (error) {
      setProblem(whyNot(client, error, reason(error, otherwise)));
    } finally {
      setBusy(null);
    }
  };
  const signIn = (app: Connection) =>
    attempt(app, async () => leaveFor((await startSignIn(app.connector)).authorizationUrl), `The sign-in to ${app.name} could not be started.`);
  const end = (app: Connection) =>
    attempt(
      app,
      async () => {
        const { revoked } = await disconnect(app.connector);
        await refreshConnections(client);
        setSaid(
          revoked
            ? `${app.name} is disconnected.`
            : `Disconnected here, but ${app.name} did not confirm it. You can end the sign-in in ${app.name} too.`,
        );
      },
      `${app.name} could not be disconnected.`,
    );

  return (
    <section aria-label="Apps">
      {apps.isError ? (
        <Notice onRetry={() => void apps.refetch()}>{reason(apps.error, "Your apps could not be loaded.")}</Notice>
      ) : apps.isPending ? (
        <div role="status" aria-label="Loading your apps" className="h-[100px] animate-pulse rounded-lg bg-muted" />
      ) : apps.data.length === 0 ? (
        <p className="border-y border-border py-[18px] text-muted-foreground">
          No apps have been set up for this yet. An administrator can add them.
        </p>
      ) : (
        <ul className="border-b border-border">
          {apps.data.map((app) => (
            <li key={app.connector} className="flex flex-wrap items-center gap-x-5 gap-y-3 border-t border-border py-[18px]">
              <div className="min-w-0 flex-[1_1_220px]">
                <div className="text-base font-semibold">{app.name}</div>
                {app.description && <p className="max-w-[62ch] break-words text-[13px]">{app.description}</p>}
                <Standing app={app} />
              </div>
              <AppButton app={app} busy={busy !== null} onSignIn={() => void signIn(app)} onEnd={() => void end(app)} />
            </li>
          ))}
        </ul>
      )}
      <div aria-live="polite" className="pt-2 text-[13px] text-muted-foreground empty:hidden">{said}</div>
      {problem && <Notice className="pt-2">{problem}</Notice>}
    </section>
  );
}

function Standing({ app }: { app: Connection }) {
  const [words, tone] = {
    connected: [
      app.accountLabel ? `Signed in as ${app.accountLabel}` : "Signed in",
      "text-[color-mix(in_oklch,var(--success),var(--foreground)_35%)]",
    ],
    needs_sign_in: ["Your sign-in has ended", "text-[color-mix(in_oklch,var(--warning),var(--foreground)_35%)]"],
    not_connected: ["Not connected", "text-muted-foreground"],
    not_offered: ["Not offered here any more", "text-muted-foreground"],
  }[app.state];
  return <div className={cn("break-words text-[13px]", tone)}>{words}</div>;
}

function AppButton({ app, busy, onSignIn, onEnd }: {
  app: Connection;
  busy: boolean;
  onSignIn: () => void;
  onEnd: () => void;
}) {
  const look = "h-11 rounded-[9px] px-[15px]";
  if (app.state === "needs_sign_in") {
    return (
      <div className="flex flex-wrap gap-2">
        <Button aria-label={`Sign in to ${app.name} again`} disabled={busy} onClick={onSignIn} className={look}>Sign in again</Button>
        <Button variant="ghost" aria-label={`Disconnect ${app.name}`} disabled={busy} onClick={onEnd} className={look}>Disconnect</Button>
      </div>
    );
  }
  const connect = app.state === "not_connected";
  return (
    <Button
      variant="outline"
      aria-label={`${connect ? "Connect" : "Disconnect"} ${app.name}`}
      disabled={busy}
      onClick={connect ? onSignIn : onEnd}
      className={cn(look, "bg-card")}
    >
      {connect ? "Connect" : "Disconnect"}
    </Button>
  );
}

function AskFirst({ active }: { active: boolean }) {
  const client = useAppQueryClient();
  const preferences = usePreferences(active);
  const [problem, setProblem] = useState<string | null>(null);
  const choose = async (confirmChanges: boolean) => {
    setProblem(null);
    try {
      await changePreferences(client, { confirmChanges });
    } catch (error) {
      setProblem(whyNot(client, error, "Your choice was not saved."));
    }
  };
  return (
    <fieldset className="mt-8">
      <legend className="mb-1 text-base font-semibold">When you ask it to change something</legend>
      {preferences.isError ? (
        <Notice onRetry={() => void preferences.refetch()}>Your choice could not be loaded.</Notice>
      ) : (
        ([
          [true, "Show me first and wait for my OK"],
          [false, "Do it and tell me after"],
        ] as const).map(([value, words]) => (
          <label key={words} className="flex min-h-11 items-center gap-3">
            <input
              type="radio"
              name="ask-first"
              checked={preferences.data?.confirmChanges === value}
              disabled={!preferences.data}
              onChange={() => void choose(value)}
              className="size-[18px] accent-primary"
            />
            {words}
          </label>
        ))
      )}
      {problem && <Notice>{problem}</Notice>}
    </fieldset>
  );
}

/** What the Assistant is told in every chat of this person's. */
function ForYou({ active }: { active: boolean }) {
  const client = useAppQueryClient();
  // The choice above reads the same answer, and says when there is none.
  const { data } = usePreferences(active);
  if (!data) return null;
  return (
    <div className="mt-8">
      <Instructions
        label="How to work for you"
        placeholder="Anything the Assistant should know or do in every chat of yours"
        saved={data.instructions}
        onSave={(instructions) => changePreferences(client, { instructions })}
      />
    </div>
  );
}
