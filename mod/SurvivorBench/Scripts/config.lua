-- SurvivorBench settings. Restart the game after editing.
return {
    record_key = "F7",          -- start/stop recording a route
    section_key = "F9",         -- while recording: start a new section (town, wilds, ...)
    test_key = "F8",            -- replay the last recorded route without measuring; again to cancel
    sample_interval = 0.05,     -- seconds between recorded route points
    max_record_seconds = 300,

    -- "actor": a separate camera flies the exact recorded view (preferred).
    -- "pawn":  only Cal is moved and the game's own camera follows. Use this if
    --          "actor" shows a frozen or wrong view.
    camera = "actor",
}
