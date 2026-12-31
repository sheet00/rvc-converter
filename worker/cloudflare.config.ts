import { bindings, defineConfig } from "cf/config";

/**
 * Secret-like files were detected but not read or migrated: .dev.vars. Only `secrets.required` entries are migrated.
 * @see https://developers.cloudflare.com/workers/configuration/secrets/
 */

export default defineConfig({
	worker: {
		name: "rvc-converter-api",
		compatibilityDate: "2026-12-01",
		compatibilityFlags: [
			"nodejs_compat",
		],
		entrypoint: "src/index.ts",
		workersDev: false,
		previewUrls: false,
		observability: {
			enabled: true,
		},
		env: {
			ALLOWED_ORIGIN: bindings.text("https://rvc-converter-frontend.sheet00.workers.dev"),
			MAX_FILE_BYTES: bindings.text("10485760"),
			MODAL_ENDPOINT_URL: bindings.secret(),
			MODAL_API_KEY: bindings.secret(),
		},
	},
});
