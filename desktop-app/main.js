const { app, BrowserWindow, session, Menu, shell } = require('electron');

// Yahan apni dashboard ka address aur secret key daalo
const APP_URL = 'https://YOUR-APP.onrender.com';
const APP_KEY = 'CHANGE-ME-long-secret'; // Render ke DESKTOP_APP_KEY jaisa hi

app.whenReady().then(() => {
  Menu.setApplicationMenu(null);
  const origin = new URL(APP_URL).origin;
  session.defaultSession.webRequest.onBeforeSendHeaders({ urls: [origin + '/*'] }, (d, cb) => {
    cb({ requestHeaders: { ...d.requestHeaders, 'X-App-Key': APP_KEY } });
  });
  const win = new BrowserWindow({ width: 1300, height: 850, webPreferences: { devTools: false } });
  win.setContentProtection(true); // screen recording / screenshot me window nahi aati
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => {
    if (new URL(url).origin !== origin) e.preventDefault();
  });
  win.loadURL(APP_URL);
});

app.on('window-all-closed', () => app.quit());
