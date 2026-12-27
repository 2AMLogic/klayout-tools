//! Input validation shared by the closed-form and numerical eddy-current kernels.

use super::LayeredMedium;

impl LayeredMedium {
    /// Endpoints must be finite, above any ground plane and in lossless layers.
    /// At an interface, `layer_of` assigns the point to the layer above.
    pub(super) fn eddy_check(
        &self,
        frequency_hz: f64,
        source: [f64; 3],
        field: [f64; 3],
    ) -> Result<(), String> {
        if !(frequency_hz.is_finite() && frequency_hz > 0.0) {
            return Err(
                "the eddy-current kernel needs an explicit positive frequency in Hz".to_string(),
            );
        }
        for (label, point) in [("source", source), ("field", field)] {
            if !point.iter().all(|c| c.is_finite()) {
                return Err(format!("{label} point must have finite coordinates"));
            }
            if let Some(ground) = self.ground_z_um.filter(|&ground| point[2] <= ground) {
                return Err(format!(
                    "{label} point at z = {} um lies on or below the ground plane at z = {ground} \
                     um",
                    point[2]
                ));
            }
            let layer = &self.layers[self.layer_of(point[2])];
            if layer.conductivity_s_per_m > 0.0 {
                return Err(format!(
                    "{label} point at z = {} um lies in the conductive layer z = {}..{} um ({} \
                     S/m): the eddy-current kernel describes horizontal currents in lossless \
                     layers, not inside a conductor",
                    point[2], layer.z0_um, layer.z1_um, layer.conductivity_s_per_m
                ));
            }
        }
        Ok(())
    }
}
