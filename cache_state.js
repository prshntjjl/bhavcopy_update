const fs = require("fs");
const { restoreCache, saveCache } = require("@actions/cache");

const command = process.argv[2];
const key = process.argv[3];

function existingPaths() {
  return ["chats.json", "state.json"].filter((path) => fs.existsSync(path));
}

async function main() {
  const paths = existingPaths();
  if (command === "restore") {
    const restored = await restoreCache(["chats.json", "state.json"], key, ["bhavcopy-state-"]);
    console.log(restored ? `state restored ${restored}` : "no stored state");
    return;
  }
  if (command === "save") {
    if (!paths.length) {
      console.log("state store skipped: no files");
      return;
    }
    const id = await saveCache(paths, key);
    console.log(`state stored ${id}`);
    return;
  }
  throw new Error(`unknown command ${command}`);
}

main().catch((error) => {
  const message = error && error.message ? error.message : error;
  console.log(`state store skipped: ${message}`);
  process.exit(0);
});
