const REPO = "https://github.com/pajiala99/parchi";

/** Shown in place of the upload area when the API does not answer. */
export function Offline() {
  const local = ["localhost", "127.0.0.1"].includes(window.location.hostname);
  return (
    <div className="offline card" role="status">
      <div className="drop-title">{local ? "The API is not answering" : "The AWS side is switched off right now"}</div>
      {local ? (
        <p>
          Start it with <code>python local/devstack.py</code>, or run everything with <code>scripts/demo.sh</code>. This
          page connects by itself.
        </p>
      ) : (
        <p>
          Our copy of Parchi ran in an AWS Academy lab, which deletes everything when a session ends, so there is nothing
          to upload to at the moment. The whole pipeline also runs on a laptop with one command, no AWS account needed.
        </p>
      )}
      <div className="offline-links">
        {!local && (
          <a className="btn primary" href={`${REPO}#run-it-locally`} target="_blank" rel="noreferrer">
            Run it yourself
          </a>
        )}
        <a className="btn" href="#/how">
          How it works
        </a>
        <a className="btn" href={`${REPO}/blob/main/docs/screenshots/dashboard.png`} target="_blank" rel="noreferrer">
          See it with five bills
        </a>
      </div>
    </div>
  );
}
