import { useContext } from "react";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Text } from "../ui/Text";
import { CallApprovalContext, DecideApprovalContext } from "./approval";

/**
 * The footer of a tool card whose call needed the user's permission: what
 * the call will do, with Allow / Deny while it waits, then the decision.
 * Renders nothing for calls that didn't need permission.
 */
export function ApprovalBar() {
  const approval = useContext(CallApprovalContext);
  const decide = useContext(DecideApprovalContext);
  if (!approval) return null;

  const { toolCallId, description, allowed, done } = approval;
  return (
    <div className="flex flex-wrap items-center gap-2 border-t border-app-border px-4 py-2.5">
      {allowed === null && <Badge variant="accent">needs approval</Badge>}
      {allowed === true && (
        <Badge variant="success">{done ? "allowed" : "allowed — running…"}</Badge>
      )}
      {allowed === false && <Badge variant="neutral">denied</Badge>}
      <Text variant="caption" className="min-w-0 flex-1 break-words">
        {description}
      </Text>
      {allowed === null && (
        <div className="flex gap-2">
          <Button variant="ghost" size="sm" onClick={() => decide(toolCallId, false)}>
            Deny
          </Button>
          <Button variant="primary" size="sm" onClick={() => decide(toolCallId, true)}>
            Allow
          </Button>
        </div>
      )}
    </div>
  );
}
