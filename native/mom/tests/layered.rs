use klt_mom_native::layered::{Layer, LayeredGreen, LayeredMedium};

#[test]
fn rust_caller_can_evaluate_the_homogeneous_kernel() {
    let medium = LayeredMedium::new(
        vec![Layer {
            z0_um: f64::NEG_INFINITY,
            z1_um: f64::INFINITY,
            permittivity: 2.0,
            conductivity_s_per_m: 0.0,
        }],
        false,
    )
    .unwrap();
    let green: LayeredGreen = medium
        .greens_function(1e9, [0.0; 3], [3.0, 4.0, 0.0])
        .unwrap();
    assert_eq!(green.total().re, 1.0 / (2.0 * 5.0));
    assert_eq!(green.total().im, 0.0);
}
