/**
 * DSH development configuration for the paper-scholar plugin.
 *
 * Optional for local DSH development; the SciTrans executable ignores it. Keep the backend address
 * here so plugin source code does not hardcode the local port.
 */
export default {
  plugins: {
    'paper-scholar': {
      enabled: true,
      source: './plugins/paper-scholar',
      config: {
        fastApiEndpoint: 'http://127.0.0.1:8000',
      },
    },
  },
}
