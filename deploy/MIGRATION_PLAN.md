# Windows to Ubuntu cutover checklist

1. Record the current revision, local changes, scheduler state and service
   settings. Preserve the Windows checkout and a separate verified backup.
2. With writers stopped, copy SQLite databases including queue and archives,
   Parquet stores, model files, source assets, local settings and refresh state.
   Verify file counts and checksums. Keep the originals until recovery is proven.
3. Follow the [deployment guide](README.md) using the Ubuntu account. Check
   database and Parquet paths, network connectivity, available space and CPU
   model loading. Check that the services recover after logout and reboot.
4. Avoid overlapping scheduled writers. Observe a completed market session.
   Compare the latest dates in SQLite and Parquet, inspect queued tickers,
   restart a test worker with pending jobs, then verify the market-specific
   summary, ranking and CSV. Check the empty-session case and provider failures.
5. Check browser access through a private tunnel. Confirm that the viewer only
   exposes published results. Keep additional network access disabled until
   reviewed for the intended users.
6. Retire Windows scheduling only after successful verification. For rollback,
   stop Ubuntu writers first, preserve newly collected data and reconcile it
   with the backup before restoring the previous scheduler.
