# Build a narrated page on the work machine

Use this guide when the person asks for a narrated page: a page that walks a listener through a topic out loud and asks for decisions. Everything is built and played on the work machine. Nothing else in this kit is needed.

## What a narrated page is

A narrated page is a local web page that plays short spoken clips, for example a host who asks questions and an expert who answers them. While a clip plays, the page shows:

- the words being spoken, as read-along text,
- explanatory visuals that change with the narration,
- cards the listener answers by tapping.

## Keep it on the work machine

- Make the voices on the device. Use a speech engine that runs locally. Send no text to an online voice service.
- Publish nothing and upload nothing. Open the page from a local file or a local server only.
- Keep the listener's answers, notes and recordings on the work machine. Never print them in chat, paste them anywhere or send them to any service.

## Checks before the page is done

Run every check on the finished page. Use only tools you already have: a browser, your own file reads, and small scripts you write. A page is done only when each check passes.

1. **Cards build up over several turns.** Each card builds understanding over several spoken turns, and its question comes last. A card with only two turns fails.
   *How to check:* for each card, read its clip list. Count the turns and confirm that the question is in the last one.
2. **Every fact is spoken.** Every fact the listener needs is said out loud. A written details panel only repeats what was said and never holds a fact on its own.
   *How to check:* for each card, compare the details text with the spoken script. Every number, name and claim in the panel must also appear in the script.
3. **Every card carries its context.** Each card says what it is, why it is in front of the listener, and the one sentence that matters.
   *How to check:* read the first turns of each card's script and mark where each of the three parts is said.
4. **Visuals are real.** Use real numbers, real screenshots and real flows from the actual material. Put at least one visual on the page, and one wherever a picture makes the subject clearer. There is no upper limit. Cartoon mock-ups and placeholders fail.
   *How to check:* list each visual with its source file or data. A visual with no real source fails.
5. **Decisions have a control.** Every card where the listener decides has radio options, with the recommended option marked.
   *How to check:* for each card that asks for a decision, confirm the options render, one is marked recommended, and tapping one records the answer locally.
6. **Audio plays and the frame holds still at phone size.** Open the page at about 390 x 844, ideally in a WebKit (Safari) engine, because that is where this bug has shown up. Play every clip. Confirm each clip is heard and the visual frame never jumps backward or forward when one clip hands over to the next.
   *Known cause:* visual steps timed right at a clip boundary. Anchor each visual change to a spoken word well inside a clip, and hold the frame still across every clip change.
   *How to check:* write a small script that records which visual is showing at short steps around each clip change. The frame must stay the same from just before the change to just after it.
7. **New page, new name.** A new or rebuilt page gets a new name. Never change a page the listener is partway through.
   *How to check:* confirm the new page's file name or address differs from every earlier page, and the earlier files are unchanged.
8. **Answers stay private.** Listener answers, notes and recordings stay local.
   *How to check:* first, read the page's code for every network call (`fetch`, `XMLHttpRequest`, `WebSocket`, `sendBeacon`, form posts, remote scripts, fonts or images). The answer flow must make none. Then open the page with the browser's network log recording, answer every decision, type a note, record a voice note and reload. The log must show no request leaving the machine, only local files. Last, search your own output and every file you wrote outside the page's local answer store. None of the listener's answers may appear there.
9. **Report each result.** Done means you ran checks 1 to 8 on the finished page. Report each check by number with its result and what you looked at.
