#!/usr/bin/env python3
"""Make a gizmo handle draggable on iOS.

The symptom
-----------
Tap the Move tool in the left toolbar, the move gizmo appears in the viewport,
and the arrows do nothing.  Same for rotate and scale.

Why
---
`iosPointerUpdate:` (patch_ios_pointer.py) never presses the left mouse button.
It sends CURSOR_MOVE at touch-down, CURSOR_MOVE while moving, and only at
*release* does it emit LEFT_BUTTON_DOWN + LEFT_BUTTON_UP for a tap.  A drag past
14 px becomes MIDDLEMOUSE, i.e. `view3d.rotate`.  `handlePan:` is a no-op since
patch_ios_nav.py.

That is deliberate - a press at touch-down started `view3d.select` and turned
every one-finger drag into a box-select instead of orbiting the view.  But it
also makes gizmos impossible to drag: `wm_handlers_do_gizmo_handler` reaches
`GIZMOGROUP_OT_gizmo_tweak` from a **LEFTMOUSE press** and from nothing else.

v15 got the press out but the handle still would not move.  Why:
`gizmo_tweak_invoke()` reads `gzmap->gzmap_context.highlight` and returns
`OPERATOR_CANCELLED` the moment it is null - it never re-hit-tests.  v15 sent
`CURSOR_MOVE` immediately before `LEFT_BUTTON_DOWN`, and that CURSOR_MOVE makes
`wm_handlers_do_gizmo_handler` run `wm_gizmomap_highlight_find()` again.  When
that second hit-test does not land on the same gizmo the highlight is cleared,
so the press that follows has nothing to tweak.  Symptom exactly matches what
was reported: the handle lights up (the touch-down hit-test worked) but dragging
it does nothing, and the view does not orbit either because `iosptr_moved` was
already set to keep MIDDLEMOUSE out of the way.

What this does
--------------
Keep the whole existing policy and add one branch: when the touch went down on a
gizmo handle, that touch becomes a LEFTMOUSE press/move/release.  Everywhere
else nothing changes - taps are still clicks, one-finger drags still orbit.

"Went down on a gizmo handle" is answered by Blender, not guessed here:
`wm_handlers_do_gizmo_handler` already hit-tests the cursor against the gizmo
maps on every MOUSEMOVE (that is what makes the handle highlight under the
mouse).  It now also publishes the result, plus a sequence number -

    ghost_ios_gizmo_hover  1 when a gizmo was under the cursor
    ghost_ios_hover_xy     where that hit-test happened
    ghost_ios_hover_seq    bumped on every hit-test

and the touch layer waits until the sequence has moved past the value recorded
at touch-down.  Without that wait the first finger move can read the previous
gesture's hover, which is how a stale hit can fire.

The press is sent **without** a preceding CURSOR_MOVE (v16): the highlight set
by the touch-down move is exactly the one `gizmo_tweak_invoke` wants, and a
second hit-test can only take it away.  The press therefore carries the
touch-down coordinates, which is where Blender found the handle.

Idempotent: guarded by the IOS-GZDRAG marker.
"""

from __future__ import annotations

import sys
from pathlib import Path

MARK = "IOS-GZDRAG"

WIN = "intern/ghost/intern/GHOST_WindowIOS.mm"
WMEV = "source/blender/windowmanager/intern/wm_event_system.cc"

# --- 1. GHOST: the globals Blender writes and this file reads ---------------
STATE_OLD = """/* IOS-PTR: state */
/* IOS-PTR: state of the tap driven by the view touch callbacks. */
static BOOL iosptr_down = NO;
static BOOL iosptr_moved = NO;
static BOOL iosptr_drag_active = NO;"""

STATE_NEW = """/* IOS-GZDRAG: hit-test hand-off from source/blender/windowmanager.
 *
 * `wm_handlers_do_gizmo_handler` writes these on every MOUSEMOVE, so the touch
 * layer can tell a touch that landed on a gizmo handle from one that landed on
 * empty space.  Defined here, not there: GHOST is linked before the window
 * manager, so the definition has to live on this side. */
extern "C" {
int ghost_ios_gizmo_hover = 0;
int ghost_ios_hover_xy[2] = {0, 0};
unsigned int ghost_ios_hover_seq = 0;
}

""" + STATE_OLD + """
/* IOS-GZDRAG: a LEFTMOUSE press went out from the touch layer and its release
 * has not been sent yet.  ONE per touch, never set for taps. */
static BOOL iosptr_left_active = NO;
/* IOS-GZDRAG: the press waits until the hover flag belongs to THIS touch, and
 * is sent on its own so the gizmo handler cannot re-hit-test and drop the
 * highlight that `gizmo_tweak_invoke` is about to read. */
static BOOL iosptr_gz_done = NO;
static int iosptr_gz_wait = 0;
static unsigned int iosptr_hover_seq_at_down = 0;"""

# --- 2. reset on touch-down -------------------------------------------------
DOWN_OLD = """    iosptr_down = YES;
    iosptr_moved = NO;
    iosptr_drag_active = NO;
    iosptr_token = (uintptr_t)iosptr_touch;"""

DOWN_NEW = """    iosptr_down = YES;
    iosptr_moved = NO;
    iosptr_drag_active = NO;
    iosptr_left_active = NO;
    iosptr_gz_done = NO;
    iosptr_gz_wait = 3;
    iosptr_hover_seq_at_down = ghost_ios_hover_seq;
    iosptr_token = (uintptr_t)iosptr_touch;"""

# --- 3. the decision, taken on every move until it fires --------------------
FIRST_OLD = """  if (phase == 1) {
    iosptr_last = iosptr_p;"""

FIRST_NEW = """  if (phase == 1) {
    iosptr_last = iosptr_p;

    /* IOS-GZDRAG: was the finger put down on a gizmo handle?
     *
     * The CURSOR_MOVE that went out at touch-down is processed by the main loop
     * afterwards, so the flag has to be read once the sequence has moved past
     * the value it had at touch-down.  `iosptr_gz_wait` bounds the wait: if the
     * gizmo handler never runs (pointer over a panel, no gizmo group), the
     * gesture must still be allowed to become an orbit. */
    if (!iosptr_gz_done && !iosptr_left_active && !iosptr_drag_active) {
      if ((ghost_ios_hover_seq == iosptr_hover_seq_at_down) && (iosptr_gz_wait > 0)) {
        iosptr_gz_wait--;
        fprintf(stdout,
                "[IOSPTR] gz-wait seq=%u wait=%d\\n",
                ghost_ios_hover_seq,
                iosptr_gz_wait);
      }
      else {
        iosptr_gz_done = YES;
        fprintf(stdout,
                "[IOSPTR] gz-probe hover=%d h=%d,%d s=%.0f,%.0f seq=%u\\n",
                ghost_ios_gizmo_hover,
                ghost_ios_hover_xy[0],
                ghost_ios_hover_xy[1],
                iosptr_start.x,
                iosptr_start.y,
                ghost_ios_hover_seq);
        if (ghost_ios_gizmo_hover != 0) {
          iosptr_left_active = YES;
          /* Also marks the gesture as "not a tap", which keeps the click on
           * release and the 14 px MIDDLEMOUSE orbit out of the way. */
          iosptr_moved = YES;
          /* No CURSOR_MOVE here on purpose: the highlight from touch-down is
           * already the one `gizmo_tweak_invoke` reads, and re-sending it makes
           * the gizmo handler hit-test again - if that one misses, the press
           * finds a null highlight and is cancelled. */
          UserInputEvent iosptr_press(&iosptr_start, nullptr, nullptr, false);
          iosptr_press.add_event(UserInputEvent::EventTypes::LEFT_BUTTON_DOWN);
          [self generateUserInputEvents:iosptr_press];
          fprintf(stdout,
                  "[IOSPTR] gizmo-press s=%.0f,%.0f h=%d,%d\\n",
                  iosptr_start.x,
                  iosptr_start.y,
                  ghost_ios_hover_xy[0],
                  ghost_ios_hover_xy[1]);
        }
      }
    }"""

# --- 4. release -------------------------------------------------------------
UP_OLD = """  UserInputEvent iosptr_end(&iosptr_p, nullptr, nullptr, false);
  iosptr_end.add_event(UserInputEvent::EventTypes::CURSOR_MOVE);
  if (iosptr_drag_active) {"""

UP_NEW = """  UserInputEvent iosptr_end(&iosptr_p, nullptr, nullptr, false);
  iosptr_end.add_event(UserInputEvent::EventTypes::CURSOR_MOVE);
  if (iosptr_left_active) {
    /* IOS-GZDRAG: finish the gizmo drag started on the first move. */
    iosptr_end.add_event(UserInputEvent::EventTypes::LEFT_BUTTON_UP);
    iosptr_left_active = NO;
    fprintf(stdout, "[IOSPTR] gizmo-release\\n");
  }
  else if (iosptr_drag_active) {"""

# --- 5. gesture abandoned (second finger, cancel) --------------------------
CANCEL_OLD = """    if (iosptr_drag_active) {
      /* Close the MIDDLEMOUSE drag cleanly before abandoning the gesture. */
      UserInputEvent iosptr_cancel(nullptr, nullptr, nullptr, false);
      iosptr_cancel.add_event(UserInputEvent::EventTypes::MIDDLE_BUTTON_UP);
      [self generateUserInputEvents:iosptr_cancel];
      iosptr_drag_active = NO;
    }"""

CANCEL_NEW = """    if (iosptr_left_active) {
      /* IOS-GZDRAG: drop the LEFTMOUSE press before the gesture is abandoned,
       * otherwise the gizmo modal keeps the pointer grabbed and the next touch
       * lands inside it.  A button event carries no coordinates, so `nullptr`
       * here is safe - same as the MIDDLEMOUSE case below. */
      UserInputEvent iosptr_gzcancel(nullptr, nullptr, nullptr, false);
      iosptr_gzcancel.add_event(UserInputEvent::EventTypes::LEFT_BUTTON_UP);
      [self generateUserInputEvents:iosptr_gzcancel];
      iosptr_left_active = NO;
    }
    if (iosptr_drag_active) {
      /* Close the MIDDLEMOUSE drag cleanly before abandoning the gesture. */
      UserInputEvent iosptr_cancel(nullptr, nullptr, nullptr, false);
      iosptr_cancel.add_event(UserInputEvent::EventTypes::MIDDLE_BUTTON_UP);
      [self generateUserInputEvents:iosptr_cancel];
      iosptr_drag_active = NO;
    }"""

# --- 6. build tag -----------------------------------------------------------
TAG_OLD = '  iosdbg_slot(7, "V14 tapclick middrag dedupe350");'
TAG_NEW = '  iosdbg_slot(7, "V15 tapclick middrag gzdrag V16seq");'

# --- 7. WM: declare the globals -------------------------------------------
DECL_OLD = """#if defined(__APPLE__)
/* IOS-PROBE: implemented in GHOST_WindowIOS.mm, paints the on-screen read-out. */
extern "C" void iosdbg_slot(int idx, const char *text);
#endif"""

DECL_NEW = DECL_OLD + """

#if defined(__APPLE__)
/* IOS-GZDRAG: defined in GHOST_WindowIOS.mm, written by the gizmo handler
 * below.  The iOS touch layer reads it to decide whether a finger that went
 * down on a gizmo handle has to become a LEFTMOUSE press. */
extern "C" {
extern int ghost_ios_gizmo_hover;
extern int ghost_ios_hover_xy[2];
extern unsigned int ghost_ios_hover_seq;
}
#endif"""

# --- 8. WM: publish the hit-test result ------------------------------------
PUB_OLD = """    wm_gizmomap_highlight_handled(gzmap);
  }"""

PUB_NEW = """    wm_gizmomap_highlight_handled(gzmap);

#if defined(__APPLE__)
    /* IOS-GZDRAG: hand the hit-test result to the iOS touch layer.  `gz` is the
     * gizmo that `wm_gizmomap_highlight_find` just found under the cursor, and
     * `event->xy` is where it found it.  The sequence number lets the touch
     * layer wait for the hit-test that belongs to its own gesture instead of
     * reading a leftover from the previous one. */
    ghost_ios_gizmo_hover = (gz != nullptr) ? 1 : 0;
    if (gz != nullptr) {
      ghost_ios_hover_xy[0] = event->xy[0];
      ghost_ios_hover_xy[1] = event->xy[1];
    }
    ghost_ios_hover_seq++;

    /* Only on a change of state: this runs for every mouse-move, logging each
     * one would bury the rest of the log.  `mval` is region-relative, so the
     * pair (xy, mval) shows whether the coordinate space is what the touch
     * layer assumes. */
    {
      static const wmGizmo *iosgz_last = nullptr;
      if (gz != iosgz_last) {
        printf("[IOSGZ] hl xy=%d,%d mval=%d,%d gz=%p part=%d\\n",
               event->xy[0],
               event->xy[1],
               event->mval[0],
               event->mval[1],
               (const void *)gz,
               part);
        fflush(stdout);
        iosgz_last = gz;
      }
    }
#endif
  }"""

# --- 9. WM: log the press arriving (did the tweak path get entered?) -------
PRESS_OLD = """  if (gz && ISMOUSE(event->type) && event->val == KM_PRESS) {
    /* Remove any tooltips on mouse down. #83589 */
    WM_tooltip_clear(C, CTX_wm_window(C));
  }"""

PRESS_NEW = """  if (gz && ISMOUSE(event->type) && event->val == KM_PRESS) {
    /* Remove any tooltips on mouse down. #83589 */
    WM_tooltip_clear(C, CTX_wm_window(C));

#if defined(__APPLE__)
    /* IOS-GZDRAG: the touch layer only sends a press when it believes a handle
     * is under the finger, so this line appearing means the press reached the
     * gizmo handler with a live highlight. */
    printf("[IOSGZ] press xy=%d,%d mval=%d,%d gz=%p part=%d\\n",
           event->xy[0],
           event->xy[1],
           event->mval[0],
           event->mval[1],
           (const void *)gz,
           gz->highlight_part);
    fflush(stdout);
#endif
  }"""


def patch_file(path: Path, rules, label: str) -> None:
    if not path.is_file():
        raise SystemExit(f"::error::missing file {path}")
    text = path.read_text(encoding="utf-8")
    if MARK in text:
        print(f"  already  {path}")
        return
    for old, new, what in rules:
        hits = text.count(old)
        if hits != 1:
            raise SystemExit(f"{path}: anchor not unique ({hits} hits): {what}")
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")
    print(f"  patched  {path} ({len(rules)} rules, {label})")


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    patch_file(
        root / WIN,
        [
            (STATE_OLD, STATE_NEW, "ghost globals"),
            (DOWN_OLD, DOWN_NEW, "touch-down reset"),
            (FIRST_OLD, FIRST_NEW, "first-move decision"),
            (UP_OLD, UP_NEW, "release"),
            (CANCEL_OLD, CANCEL_NEW, "abandon"),
            (TAG_OLD, TAG_NEW, "build tag"),
        ],
        "ghost",
    )
    patch_file(
        root / WMEV,
        [
            (DECL_OLD, DECL_NEW, "declarations"),
            (PUB_OLD, PUB_NEW, "publish"),
            (PRESS_OLD, PRESS_NEW, "press log"),
        ],
        "wm",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
