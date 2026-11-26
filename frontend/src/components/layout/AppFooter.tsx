/**
 * App footer with the source attributions required by the data licenses (design §13.1–13.2):
 * S2 API license §4 ("Paper data from Semantic Scholar", no S2 logo/marks) and the arXiv
 * acknowledgement. T10 adds per-field source hints on the paper page later.
 */

export function AppFooter() {
  return (
    <footer className="border-t px-6 py-4 text-xs leading-relaxed text-muted-foreground">
      <p>
        Paper data from{" "}
        <a
          href="https://www.semanticscholar.org/"
          target="_blank"
          rel="noreferrer"
          className="underline underline-offset-2 hover:text-foreground"
        >
          Semantic Scholar
        </a>
        . Thank you to{" "}
        <a
          href="https://arxiv.org/"
          target="_blank"
          rel="noreferrer"
          className="underline underline-offset-2 hover:text-foreground"
        >
          arXiv
        </a>{" "}
        for use of its open access interoperability.
      </p>
    </footer>
  );
}
