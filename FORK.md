# Discord on v1

The fork keeps the stock session queue, delivery owners and automatic title pipeline.

- A standalone Working post starts before media downloads and is reused until the last reply — `test_working_precedes_download_and_leaves_only_the_reply`.
- Mixed photo and text batches keep arrival order, visible numbers and per-message recovery records — `test_working_precedes_download_and_leaves_only_the_reply`.
- A late Working post survives silence, interruption or failed delivery — `test_late_working_post_requires_confirmed_delivery`.
- Linked previews, overflow and recent activity fit the Discord message limit — `test_queue_overflow_links_and_activity_fit`.
- The model note and default reply target identify the newest member without changing stored text — `test_merged_note_and_reply_target_the_latest_member`.
- Replay preserves merged IDs and accepts single-message rows from v1 — `test_replay_restores_first_id_and_all_members`.
- Automatic thread titles preserve the prompt’s original thread context — `test_auto_thread_first_turn_pins_the_threads_topic`.
- Manual threads can opt in to automatic titles. `/rename` checks Discord and protects newer human decisions — `test_manual_rename_claim_and_confirmation`.
- Title Case generation uses a longer opener and clean recent history — `test_regeneration_uses_clean_recent_history`.
- Drafts stay out of replies, downloads and history — `test_reply_cannot_import_draft_or_progress` and `test_fetch_channel_context_stops_at_self_message_and_reverses_to_chronological_order`.
- A rate limit suppresses seed fallback and repeat notices in that parent — `test_thread_limit_and_draft_receipts`.
- Threads default to seven days unless the caller selects another supported duration — `test_create_standalone_thread`, `test_auto_create_thread_strips_mention_syntax_from_name` and `test_handle_thread_create_slash_reports_success`.
