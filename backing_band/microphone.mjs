export function microphoneErrorMessage(name) {
  switch (name) {
    case "NotAllowedError":
      return "Microphone access wasn’t granted. Allow it in your browser’s site settings and try again, or try the demo.";
    case "NotFoundError":
      return "No microphone found. Connect one and try again, or try the demo.";
    case "NotReadableError":
      return "Could not use the microphone. Check your device or close other apps using it, then try again. You can also try the demo.";
    default:
      return "Could not access the microphone. Check your device and try again, or try the demo.";
  }
}
