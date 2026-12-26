/**
 * An explanation behind a mark or a small (i): it opens on hover, on keyboard focus of the click, and on a tap, so it
 * works on a phone too, where a `title` never shows. `label` names the (i), or follows the words of a `trigger`.
 */
import * as PopoverPrimitive from "@radix-ui/react-popover";
import { IconInfoCircle } from "@tabler/icons-react";
import * as React from "react";
import { cn } from "@/lib/utils";

export function Explain({ label, children, trigger, className }: { label: string; children: React.ReactNode; trigger?: React.ReactNode; className?: string }): React.JSX.Element {
  const [open, setOpen] = React.useState(false);
  const id = React.useId();
  const button = React.useRef<HTMLButtonElement>(null);
  // opened by a tap it would stay in the air while the page under it scrolls
  React.useEffect(() => {
    if (!open) return;
    const close = (): void => { setOpen(false); };
    window.addEventListener("scroll", close, true);
    return () => { window.removeEventListener("scroll", close, true); };
  }, [open]);
  return (
    <PopoverPrimitive.Root open={open} onOpenChange={setOpen}>
      <PopoverPrimitive.Anchor asChild>
        <button
          ref={button}
          type="button"
          aria-label={trigger === undefined ? label : undefined}
          aria-expanded={open}
          aria-describedby={open ? id : undefined}
          onClick={() => { setOpen(true); }}
          onPointerEnter={(e) => { if (e.pointerType === "mouse") setOpen(true); }}
          onPointerLeave={(e) => { if (e.pointerType === "mouse") setOpen(false); }}
          onBlur={() => { setOpen(false); }}
          className={cn(
            "cursor-help rounded-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
            trigger === undefined && "inline-flex size-6 shrink-0 items-center justify-center text-muted-foreground hover:text-foreground",
            className,
          )}
        >
          {trigger === undefined ? <IconInfoCircle className="size-4" aria-hidden /> : <>{trigger}<span className="sr-only">. {label}</span></>}
        </button>
      </PopoverPrimitive.Anchor>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          id={id}
          role="tooltip"
          side="top"
          sideOffset={6}
          collisionPadding={8}
          // a press on its own button is no press outside: hover has opened it, and the click must not close it
          onInteractOutside={(e) => { if (button.current?.contains(e.target as Node) === true) e.preventDefault(); }}
          onOpenAutoFocus={(e) => { e.preventDefault(); }}
          onCloseAutoFocus={(e) => { e.preventDefault(); }}
          className="z-[60] flex w-max max-w-[min(20rem,calc(100vw-1rem))] flex-col gap-1.5 rounded-lg border bg-popover px-3 py-2 text-left text-xs leading-relaxed text-popover-foreground shadow-lg outline-none"
        >
          {children}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
