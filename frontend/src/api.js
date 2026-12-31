export async function convertAudio(file, settings) {
  const form = new FormData();
  form.append("file", file);
  for (const [key, value] of Object.entries(settings)) form.append(key, value);
  const response = await fetch(`${import.meta.env.VITE_API_URL || ""}/api/convert`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `変換に失敗しました（${response.status}）`);
  }
  return response.blob();
}
