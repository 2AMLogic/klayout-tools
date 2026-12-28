use super::*;

#[test]
fn an_optional_cutoff_moves_only_the_pairs_that_cross_the_moved_boundary() {
    // The solved-matrix sensitivity gate also passes if the fill ignores its cutoff.
    // Check the kernel selected for each pair and exercise crossings in both directions.
    let conductors = vec![plate("top", 1.0), plate("bottom", 0.0)];
    let panels = discretize(&conductors, 1.0).unwrap();
    let eps = EPS0_SI;
    let greens = 1.0 / (4.0 * std::f64::consts::PI * eps);
    let nominal = build_potential_matrix(&panels, eps);
    let centroid_only = build_potential_matrix_with_kernel(&panels, eps, None);

    for i in 0..panels.len() {
        assert_eq!(centroid_only[(i, i)], nominal[(i, i)]);
        for j in (i + 1)..panels.len() {
            let centroid = greens * (1.0 / distance(&panels[i].center, &panels[j].center));
            assert_eq!(centroid_only[(i, j)], centroid);
            assert_eq!(centroid_only[(j, i)], centroid);
        }
    }

    let mut switched = [0_usize; 2];
    for (side, multiple) in [2.4_f64, 3.6].into_iter().enumerate() {
        let moved = build_potential_matrix_with_kernel(&panels, eps, Some(multiple));
        for i in 0..panels.len() {
            assert_eq!(moved[(i, i)], nominal[(i, i)]);
            for j in (i + 1)..panels.len() {
                let (a, b) = (&panels[i], &panels[j]);
                let crosses =
                    panels_are_near_field(a, b) != panels_are_near_field_within(a, b, multiple);
                let expected = match (crosses, side) {
                    (false, _) => nominal[(i, j)],
                    // Lowered to 2.4: near at 3.0, far now.
                    (true, 0) => centroid_only[(i, j)],
                    // Raised to 3.6: far at 3.0, near now.
                    (true, _) => greens * panel_pair_near_field_kernel(a, b),
                };
                assert_eq!(moved[(i, j)], expected, "pair ({i}, {j}) at {multiple}");
                assert_eq!(moved[(j, i)], expected, "pair ({i}, {j}) at {multiple}");
                switched[side] += usize::from(crosses);
            }
        }
    }
    assert!(
        switched.iter().all(|&count| count > 0),
        "the fixture must walk pairs across the boundary in both directions, or this \
         pins nothing (switched: {switched:?})"
    );
}
