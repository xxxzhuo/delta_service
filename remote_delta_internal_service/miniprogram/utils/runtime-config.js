// Shared runtime-config bootstrap for the mini program.
// The real machine-specific values are generated into
// `runtime-config.generated.js` from `deploy/config/app-config.yaml`.
//
// If this file is loaded before rendering, keep a clear placeholder so page
// code can tell the developer exactly which command must be executed.
try {
  module.exports = require('./runtime-config.generated.js');
} catch (error) {
  module.exports = {
    browserOrigin: '__RENDER_REQUIRED__',
    publicOrigin: '__RENDER_REQUIRED__',
    apiBaseUrl: '__RENDER_REQUIRED__',
    opsBaseUrl: '__RENDER_REQUIRED__',
    adminBaseUrl: '__RENDER_REQUIRED__',
    engineerBaseUrl: '__RENDER_REQUIRED__',
    customerBaseUrl: '__RENDER_REQUIRED__',
    deltaProcessor: {
      enabled: false,
      requireVehiclePlate: false,
    },
  };
}
