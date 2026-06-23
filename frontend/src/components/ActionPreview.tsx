interface Props {
  tool: string;
  preview: Record<string, unknown>;
  busy: boolean;
  onApprove: () => void;
  onReject: () => void;
}

export default function ActionPreview({ tool, preview, busy, onApprove, onReject }: Props) {
  const warning = (preview as any).warning as string | undefined;
  return (
    <div className="panel">
      <h3 style={{ marginTop: 0 }}>Review before sending</h3>
      <p className="muted">
        Google permission is connected, but this write action (<code>{tool}</code>) still needs
        your final in-app approval. Nothing has been changed or sent yet.
      </p>
      {warning && <p className="warn-text">{warning}</p>}
      <div className="preview">
        <pre className="json">{JSON.stringify(preview, null, 2)}</pre>
      </div>
      <div className="row" style={{ marginTop: 14 }}>
        <button className="btn primary" disabled={busy} onClick={onApprove}>Approve &amp; run</button>
        <button className="btn" disabled={busy} onClick={onReject}>Reject</button>
      </div>
    </div>
  );
}
