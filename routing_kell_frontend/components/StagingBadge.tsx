const IS_STAGING = process.env.NEXT_PUBLIC_KEL_ENV === "staging";

export default function StagingBadge() {
  if (!IS_STAGING) return null;

  return (
    <div
      role="status"
      aria-label="Staging environment"
      style={{
        position: "fixed",
        left: 12,
        bottom: 12,
        zIndex: 9999,
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        padding: "4px 10px",
        borderRadius: 9999,
        background: "rgba(255, 224, 102, 0.92)",
        color: "#1a1814",
        fontSize: 11,
        fontWeight: 600,
        letterSpacing: "0.06em",
        textTransform: "uppercase",
        boxShadow: "0 2px 10px rgba(0, 0, 0, 0.10)",
        backdropFilter: "blur(8px)",
        pointerEvents: "none",
        userSelect: "none",
      }}
    >
      <span
        aria-hidden="true"
        style={{
          width: 6,
          height: 6,
          borderRadius: "50%",
          background: "#b45309",
        }}
      />
      STAGING
    </div>
  );
}
