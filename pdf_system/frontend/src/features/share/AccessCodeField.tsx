import { useId } from "react";

interface AccessCodeFieldProps {
  mode: "create" | "visit";
  value: string;
  onChange: (code: string) => void;
  disabled?: boolean;
}

export default function AccessCodeField({
  mode,
  value,
  onChange,
  disabled,
}: AccessCodeFieldProps) {
  const hintId = useId();
  const creating = mode === "create";
  return (
    <label>
      <span>
        提取码
        <span className="muted">
          {creating ? "（可选）" : "（如分享者设置）"}
        </span>
      </span>
      <input
        aria-label="提取码"
        aria-describedby={hintId}
        disabled={disabled}
        maxLength={32}
        autoComplete="off"
        autoCapitalize="none"
        spellCheck={false}
        placeholder={creating ? "不填写则无需提取码" : "无提取码可直接访问"}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <span className="muted" id={hintId} style={{ textWrap: "balance" }}>
        1–32 位，仅限英文字母或数字，可混用，区分大小写。
      </span>
    </label>
  );
}
