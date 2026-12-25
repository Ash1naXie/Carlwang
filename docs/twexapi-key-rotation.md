# TwexAPI production key rotation

This procedure applies to the root `start_service.sh` crawler on
`dex-crawling:/home/ubuntu/Carlwang`. It keeps credentials in the Git-ignored
`.env` file. Never put a real key in Git, an Issue, a PR, a shell command, or a log.

1. Confirm the deployment branch is `main` at the reviewed merge commit, and
   inspect the running PID and its `--interval` and `--hours-limit` arguments.
   Wait for the current crawl to finish and commit its three List checkpoints
   before stopping it.
2. Back up `.env` on the server with mode `600`, and archive `service.log` because
   `start_service.sh start` replaces its contents. Preserve unrelated runtime
   files and changes.
3. Enter the replacement key through a non-echoing terminal prompt. Write only
   `TWEXAPI_KEY=<key>` to a temporary file with mode `600`, then atomically replace
   `.env`. Keep the backup on the server for rollback. Check key presence and
   file permissions without displaying the key.
4. Validate the new key with TwexAPI's read-only
   [`GET /balance`](https://docs.twexapi.io/api-reference/balance-endpoints/get-balance-api-balance-get)
   before stopping the old process. Check the HTTP and response status without
   logging the key. If validation fails, restore `.env` and leave the service
   running.
5. Signal only the PID in `twitter-crawler.pid` after verifying its working
   directory and command. Wait for exit, then run `./start_service.sh start`
   from the project root. Do not use the broad `stop` or `restart` action on a
   host with other scheduled `main.py` processes.
6. Verify exactly one main crawler process, the existing monitor cron entry,
   the expected `main` SHA and arguments (`--interval 60 --hours-limit 1.5`),
   successful TwexAPI responses, the next checkpoint, and real `twitter_tweet`
   writes. A live PID alone does not confirm a successful crawl.
7. If the new process fails authentication or cannot collect data, restore the
   backed-up `.env` and restart the exact service again. Record both the failure
   and the rollback result without exposing either key.

The monitor's five-minute cron checks health; it starts the crawler with the
defaults from `start_service.sh` only when recovery is needed.
