import {
  AuiIf,
  MessagePartPrimitive,
  MessagePrimitive,
} from "@assistant-ui/react";
import { AttachmentImage } from "./AttachmentImage";
import { AttachmentChip } from "./AttachmentChip";
import { ImagePart } from "./ImagePart";

/**
 * Inline image attachment for the user's own message. A reloaded turn comes
 * back from the server as inline `image` content parts (ImagePart), so the
 * live turn renders its attachments the same way — a real image in the
 * bubble, not a chip. Non-image attachments (PDFs) fall through to the chip.
 */
function MessageAttachment() {
  return (
    <AttachmentImage
      Fallback={AttachmentChip}
      className="block w-full h-auto"
      maxHeight="20rem"
    />
  );
}

/** User text is an utterance, not markdown — preserve the typed line breaks. */
function UserText() {
  return (
    <p className="whitespace-pre-wrap break-words">
      <MessagePartPrimitive.Text />
    </p>
  );
}

/**
 * User message: a right-aligned bubble holding attachments (stacked above the
 * text, inside the bubble, so live and reloaded turns look identical).
 */
export function UserMessage() {
  return (
    <MessagePrimitive.Root className="flex w-full flex-col items-end py-2">
      <div className="chat-user-bubble min-w-0 max-w-[80%]">
        <AuiIf
          condition={(s) =>
            s.message.role === "user" && s.message.attachments.length > 0
          }
        >
          <div className="chat-user-attachments">
            <MessagePrimitive.Attachments>
              {() => <MessageAttachment />}
            </MessagePrimitive.Attachments>
          </div>
        </AuiIf>
        <MessagePrimitive.Parts components={{ Text: UserText, Image: ImagePart }} />
      </div>
    </MessagePrimitive.Root>
  );
}
