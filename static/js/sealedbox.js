(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.EurmtlSealedBox = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const BASE64_VARIANT = "ORIGINAL";

  function toUint8Array(value) {
    return value instanceof Uint8Array ? value : new Uint8Array(value);
  }

  function trimKey(value) {
    return String(value || "").trim();
  }

  function getBase64Variant(sodium) {
    return sodium.base64_variants[BASE64_VARIANT];
  }

  function bytesToBase64(sodium, bytes) {
    return sodium.to_base64(toUint8Array(bytes), getBase64Variant(sodium));
  }

  function base64ToBytes(sodium, value) {
    return sodium.from_base64(String(value || "").trim(), getBase64Variant(sodium));
  }

  function publicKeyToCurve25519(sodium, StellarSdk, publicKey) {
    const key = trimKey(publicKey);
    if (!StellarSdk.StrKey.isValidEd25519PublicKey(key)) {
      throw new Error("Expected Stellar public key (G...)");
    }
    const ed25519Public = StellarSdk.StrKey.decodeEd25519PublicKey(key);
    return sodium.crypto_sign_ed25519_pk_to_curve25519(toUint8Array(ed25519Public));
  }

  function publicKeyFromSecret(StellarSdk, secretSeed) {
    const key = trimKey(secretSeed);
    if (!StellarSdk.StrKey.isValidEd25519SecretSeed(key)) {
      throw new Error("Expected Stellar secret seed (S...)");
    }
    return StellarSdk.Keypair.fromSecret(key).publicKey();
  }

  function secretSeedToCurve25519(sodium, StellarSdk, secretSeed) {
    const key = trimKey(secretSeed);
    if (!StellarSdk.StrKey.isValidEd25519SecretSeed(key)) {
      throw new Error("Expected Stellar secret seed (S...)");
    }
    const seed = StellarSdk.StrKey.decodeEd25519SecretSeed(key);
    const ed25519Keypair = sodium.crypto_sign_seed_keypair(toUint8Array(seed));
    return sodium.crypto_sign_ed25519_sk_to_curve25519(ed25519Keypair.privateKey);
  }

  function resolveRecipientPublicKey(StellarSdk, publicOrSecretKey) {
    const key = trimKey(publicOrSecretKey);
    if (StellarSdk.StrKey.isValidEd25519PublicKey(key)) {
      return key;
    }
    if (StellarSdk.StrKey.isValidEd25519SecretSeed(key)) {
      return publicKeyFromSecret(StellarSdk, key);
    }
    throw new Error("Expected Stellar public key (G...) or secret seed (S...)");
  }

  function encryptToStellarKey(sodium, StellarSdk, publicOrSecretKey, plaintext) {
    const publicKey = resolveRecipientPublicKey(StellarSdk, publicOrSecretKey);
    const curvePublic = publicKeyToCurve25519(sodium, StellarSdk, publicKey);
    return sodium.crypto_box_seal(toUint8Array(plaintext), curvePublic);
  }

  function decryptWithStellarSecret(sodium, StellarSdk, secretSeed, ciphertext) {
    const publicKey = publicKeyFromSecret(StellarSdk, secretSeed);
    const curvePublic = publicKeyToCurve25519(sodium, StellarSdk, publicKey);
    const curveSecret = secretSeedToCurve25519(sodium, StellarSdk, secretSeed);
    return sodium.crypto_box_seal_open(toUint8Array(ciphertext), curvePublic, curveSecret);
  }

  function generateStellarKeypair(StellarSdk) {
    const keypair = StellarSdk.Keypair.random();
    return {
      publicKey: keypair.publicKey(),
      secretKey: keypair.secret(),
    };
  }

  function textToBytes(text) {
    return new TextEncoder().encode(text);
  }

  function bytesToText(bytes) {
    return new TextDecoder("utf-8", { fatal: true }).decode(toUint8Array(bytes));
  }

  function isDisplayableText(text) {
    if (text.length === 0) {
      return true;
    }
    let controlCharacters = 0;
    for (const character of text) {
      const code = character.charCodeAt(0);
      if (code < 32 && code !== 9 && code !== 10 && code !== 13) {
        controlCharacters += 1;
      }
    }
    return controlCharacters / text.length < 0.02;
  }

  function decodeDisplayText(bytes) {
    try {
      const text = bytesToText(bytes);
      return isDisplayableText(text) ? text : null;
    } catch (_error) {
      return null;
    }
  }

  function decryptedFilename(file) {
    if (!file || !file.name) {
      return "sealedbox-output.bin";
    }
    if (file.name.endsWith(".ssb")) {
      return file.name.slice(0, -4) || "sealedbox-output.bin";
    }
    return `${file.name}.decrypted`;
  }

  function encryptedFilename(file) {
    if (!file || !file.name) {
      return "sealedbox.ssb";
    }
    return `${file.name}.ssb`;
  }

  function notify(message, type) {
    if (typeof showToast === "function") {
      showToast(message, type || "info");
      return;
    }
    console.log(`${type || "info"}: ${message}`);
  }

  function formatBytes(size) {
    if (size < 1024) {
      return `${size} B`;
    }
    if (size < 1024 * 1024) {
      return `${(size / 1024).toFixed(1)} KB`;
    }
    return `${(size / 1024 / 1024).toFixed(2)} MB`;
  }

  function setButtonBusy(button, isBusy) {
    button.disabled = isBusy;
    const spinner = button.querySelector(".spinner-border");
    if (spinner) {
      spinner.classList.toggle("d-none", !isBusy);
    }
  }

  function wireUi(rootDocument, sodium, StellarSdk) {
    const element = (id) => rootDocument.getElementById("sealedbox-" + id);
    const app = element("app");
    const panel = element("result-panel");
    const result = element("result");
    const copy = element("copy-result");
    const download = element("download-result");
    const base64 = element("show-base64");
    let output = null;
    // Ignore pending file or clipboard reads after a mode change, edit or reset.
    let revision = 0;

    function resetResult() {
      revision++;
      output = null;
      panel.hidden = true;
      result.value = "";
      element("result-name").textContent = "";
      element("result-status").textContent = "";
      element("recipient").textContent = "";
    }

    function displayResult(encrypt, file, bytes, recipient) {
      const text = encrypt ? (file ? null : bytesToBase64(sodium, bytes)) : decodeDisplayText(bytes);
      const filename = encrypt ? encryptedFilename(file) : decryptedFilename(file);
      output = { bytes, filename };
      const fileResult = !!file || text === null;
      element("result-status").textContent = "✓ " + (fileResult ? "File" : "Message") +
        (encrypt ? " encrypted" : " decrypted");
      element("result-size").textContent = formatBytes(bytes.length);
      element("result-name").textContent = fileResult ? filename : "";
      element("recipient").textContent = encrypt ? "Recipient · " + recipient : "";
      result.hidden = copy.hidden = text === null;
      result.value = text ?? "";
      copy.textContent = encrypt ? "Copy Base64" : "Copy message";
      copy.classList.toggle("btn-primary", !fileResult);
      download.classList.toggle("btn-primary", fileResult);
      download.textContent = encrypt ? "Download .ssb" : (fileResult ? "Download file" : "Download");
      base64.hidden = !encrypt || !file;
      panel.hidden = false;
      panel.scrollIntoView({ block: "nearest" });
    }

    base64.addEventListener("click", () => {
      result.value = bytesToBase64(sodium, output.bytes);
      result.hidden = copy.hidden = false;
      base64.hidden = true;
    });
    download.addEventListener("click", () => {
      const url = URL.createObjectURL(new Blob([output.bytes]));
      const link = rootDocument.createElement("a");
      link.href = url;
      link.download = output.filename;
      link.click();
      URL.revokeObjectURL(url);
    });

    function setValue(input, value) {
      input.value = value;
      input.dispatchEvent(new Event("input"));
    }

    function mask(button, hidden) {
      element(button.dataset.reveal).type = hidden ? "password" : "text";
      button.setAttribute("aria-label", hidden ? "Show secret seed" : "Hide secret seed");
      button.querySelector("i").className = hidden ? "ti ti-eye" : "ti ti-eye-off";
    }

    function wireMode(encrypt) {
      const mode = encrypt ? "encrypt" : "decrypt";
      const keyType = encrypt ? "public" : "secret";
      const prefix = encrypt ? "plain" : "cipher";
      const field = (name) => element(prefix + "-" + name);
      const key = element(keyType + "-key");
      const hint = element(keyType + "-key-hint");
      const text = field("text");
      const error = field("error");
      const button = element(mode + "-button");
      const picker = field("file");
      const drop = field("file-dropzone");
      let fileMode = false;
      let selectedFile = null;

      function changed() {
        resetResult();
        error.textContent = "";
      }

      function validateKey() {
        const value = trimKey(key.value);
        const valid = encrypt ? StellarSdk.StrKey.isValidEd25519PublicKey(value) :
          StellarSdk.StrKey.isValidEd25519SecretSeed(value);
        const invalid = !!value && !valid;
        key.classList.toggle("is-valid", valid);
        key.classList.toggle("is-invalid", invalid);
        hint.classList.toggle("text-success", valid);
        hint.classList.toggle("text-danger", invalid);
        element(keyType + "-length").textContent = value.length + " / 56";
        const start = encrypt ? "G" : "S";
        if (!value) hint.textContent = "Starts with " + start + ", 56 characters.";
        else if (!value.startsWith(start)) hint.textContent = "Expected a key starting with " + start + ".";
        else if (value.length < 56) hint.textContent = "Incomplete key · " + (56 - value.length) + " characters missing";
        else if (!valid) hint.textContent = "Invalid Stellar " + (encrypt ? "public key" : "secret seed");
        else hint.textContent = encrypt ? "Valid Stellar public key" : "Valid Stellar secret seed";
        if (!encrypt) {
          element("derived").hidden = !valid;
          element("derived-key").textContent = valid ? publicKeyFromSecret(StellarSdk, value) : "";
        }
        return valid;
      }

      function selectFile(file) {
        changed();
        selectedFile = file;
        if (!file) picker.value = "";
        drop.hidden = picker.hidden = !!file;
        field("file-chip").hidden = !file;
        field("file-name").textContent = file?.name || "";
        field("file-size").textContent = file ? formatBytes(file.size) : "";
      }

      function switchInput(useFile) {
        changed();
        fileMode = useFile;
        field("text-mode").setAttribute("aria-pressed", String(!useFile));
        field("file-mode").setAttribute("aria-pressed", String(useFile));
        field("file-panel").hidden = !useFile;
        field("text-panel").hidden = useFile;
        field("label").htmlFor = useFile ? picker.id : text.id;
        field("label").textContent = useFile ? (encrypt ? "File" : "Encrypted file") :
          (encrypt ? "Message" : "Encrypted message · Base64");
        field("action").textContent = (encrypt ? "Encrypt " : "Decrypt ") + (useFile ? "file" : "message");
      }

      function updateCount() {
        const value = text.value;
        let count = 0;
        for (const character of value) count++;
        field("count").textContent = count + (count === 1 ? " character · " : " characters · ") +
          formatBytes(textToBytes(value).length);
      }

      key.addEventListener("input", () => { changed(); validateKey(); });
      text.addEventListener("input", () => { changed(); updateCount(); });
      field("text-mode").addEventListener("click", () => switchInput(false));
      field("file-mode").addEventListener("click", () => switchInput(true));
      picker.addEventListener("change", () => selectFile(picker.files[0]));
      field("file-clear").addEventListener("click", () => selectFile(null));
      drop.addEventListener("dragover", (event) => {
        event.preventDefault();
        drop.classList.add("is-over");
      });
      drop.addEventListener("dragleave", () => drop.classList.remove("is-over"));
      drop.addEventListener("drop", (event) => {
        event.preventDefault();
        drop.classList.remove("is-over");
        selectFile(event.dataTransfer.files[0]);
      });
      element(mode + "-tab").addEventListener("show.bs.tab", changed);
      button.addEventListener("click", async () => {
        changed();
        if (!validateKey()) {
          key.focus();
          if (!trimKey(key.value)) hint.textContent = encrypt ? "Enter the recipient public key." : "Enter your secret seed.";
          return;
        }
        const file = fileMode ? selectedFile : null;
        if (fileMode && !file) {
          error.textContent = "Choose a file first.";
          return;
        }
        const current = revision;
        const address = trimKey(key.value);
        setButtonBusy(button, true);
        try {
          const input = file ? new Uint8Array(await file.arrayBuffer()) :
            (encrypt ? textToBytes(text.value) : base64ToBytes(sodium, text.value));
          if (revision !== current) return;
          const bytes = encrypt ? encryptToStellarKey(sodium, StellarSdk, address, input) :
            decryptWithStellarSecret(sodium, StellarSdk, address, input);
          displayResult(encrypt, file, bytes, address);
          if (encrypt && !file) decryptMode.setCiphertext(result.value);
        } catch (exception) {
          if (revision === current) {
            error.textContent = encrypt ? exception.message :
              "Could not decrypt. Check your secret seed and the encrypted " + (file ? "file." : "Base64 message.");
          }
        } finally {
          setButtonBusy(button, false);
        }
      });

      validateKey();
      updateCount();
      switchInput(false);
      button.disabled = false;
      return {
        setCiphertext(value) {
          text.value = value;
          updateCount();
        },
        clear() {
          setValue(key, "");
          setValue(text, "");
          selectFile(null);
        },
      };
    }

    const encryptMode = wireMode(true);
    const decryptMode = wireMode(false);
    app.querySelectorAll("[data-clear]").forEach((button) => {
      button.onclick = () => setValue(element(button.dataset.clear), "");
    });
    app.querySelectorAll("[data-paste]").forEach((button) => {
      button.onclick = async () => {
        const current = revision;
        try {
          const value = await navigator.clipboard.readText();
          if (current === revision) setValue(element(button.dataset.paste), value);
        } catch {
          notify("Paste directly into the key field.", "warning");
        }
      };
    });
    app.querySelectorAll("[data-copy]").forEach((button) => {
      button.onclick = async () => {
        const source = element(button.dataset.copy);
        try {
          await navigator.clipboard.writeText(source.value ?? source.textContent);
          notify("Copied", "success");
        } catch {
          notify("Could not copy. Select and copy the text manually.", "warning");
        }
      };
    });
    app.querySelectorAll("[data-reveal]").forEach((button) => {
      button.onclick = () => mask(button, element(button.dataset.reveal).type !== "password");
    });
    element("public-from-secret").onclick = () => {
      setValue(element("public-key"), element("derived-key").textContent);
      element("encrypt-tab").click();
    };
    element("generate-key").onclick = () => {
      const pair = generateStellarKeypair(StellarSdk);
      mask(app.querySelector('[data-reveal="test-secret"]'), true);
      element("test-public").value = pair.publicKey;
      element("test-secret").value = pair.secretKey;
      element("test-pair").hidden = false;
    };
    element("use-keypair").onclick = () => {
      mask(element("secret-toggle"), true);
      setValue(element("public-key"), element("test-public").value);
      setValue(element("secret-key"), element("test-secret").value);
      element("tools").open = false;
      app.scrollIntoView({ block: "start" });
    };
    app.querySelectorAll("[data-clear-all]").forEach((button) => {
      button.onclick = () => {
        encryptMode.clear();
        decryptMode.clear();
        app.querySelectorAll("[data-reveal]").forEach((toggle) => mask(toggle, true));
        element("test-pair").hidden = true;
        element("test-secret").value = "";
        element("test-public").value = "";
        notify("Cleared", "success");
      };
    });
  }

  async function initBrowser() {
    if (!document.getElementById("sealedbox-app")) {
      return;
    }
    try {
      await self.sodium.ready;
      wireUi(document, self.sodium, self.StellarSdk);
    } catch (error) {
      notify(`Crypto initialization failed: ${error.message}`, "danger");
    }
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", initBrowser);
    } else {
      initBrowser();
    }
  }

  return {
    base64ToBytes,
    bytesToBase64,
    decodeDisplayText,
    decryptWithStellarSecret,
    decryptedFilename,
    encryptedFilename,
    encryptToStellarKey,
    generateStellarKeypair,
    isDisplayableText,
    publicKeyFromSecret,
    publicKeyToCurve25519,
    resolveRecipientPublicKey,
    secretSeedToCurve25519,
  };
});
